// .opencode/plugins/brain-emit.js — the OpenCode side of local/hooks/brain-emit.py, which Claude Code
// runs on PreToolUse and UserPromptSubmit. Every tool call and every user prompt of an OpenCode
// session becomes the same pulse on the brain page: this plugin hands THAT hook the payload Claude
// Code would send, so the cortex map, the masking and the bus stay in one implementation.
//
// It only observes: the hook runs detached, its output is ignored and nothing it does can fail,
// slow down or change the session.
//
// ON by default; OPENCODE_HOOKS_ENABLED=false turns it off (same gate as the guards).

import { existsSync } from "node:fs"
import { join } from "node:path"

const REPO_ROOT = join(import.meta.dir, "..", "..")
export const HOOK = join(REPO_ROOT, "local", "hooks", "brain-emit.py")

// OpenCode tool → the Claude Code name the cortex map and the hook's SUBJECT table know.
// Anything else (an MCP tool is `<server>_<tool>` already) keeps its own name.
const TOOL = {
  shell: "Bash",
  bash: "Bash",
  write: "Write",
  edit: "Edit",
  read: "Read",
  grep: "Grep",
  glob: "Glob",
  webfetch: "WebFetch",
  websearch: "WebSearch",
  task: "Task",
  skill: "Skill",
}
const FILE_TOOLS = new Set(["Write", "Edit", "Read"])

const off = () => process.env.OPENCODE_HOOKS_ENABLED === "false"

function python() {
  const venv = join(REPO_ROOT, ".venv", "bin", "python3")
  return existsSync(venv) ? venv : "python3"
}

// The Claude Code PreToolUse payload of one OpenCode tool call.
export function toolPayload(tool, input) {
  const name = TOOL[tool] ?? String(tool ?? "")
  const given = input && typeof input === "object" ? { ...input } : {}
  if (FILE_TOOLS.has(name) && given.file_path === undefined) given.file_path = given.path ?? given.filePath
  return { hook_event_name: "PreToolUse", tool_name: name, tool_input: given }
}

export const PROMPT_PAYLOAD = { hook_event_name: "UserPromptSubmit" }

// Hands one payload to the hook, detached. Never throws.
export function emit(payload, hook = HOOK) {
  if (!existsSync(hook)) return false
  try {
    const proc = Bun.spawn([python(), hook], {
      stdin: new Blob([JSON.stringify(payload)]),
      env: { ...process.env }, // the live environment (BRAIN_EVENTS_LOG), not the one at startup
      stdout: "ignore",
      stderr: "ignore",
    })
    proc.unref()
    return true
  } catch {
    return false
  }
}

export const BrainEmit = async () => {
  if (off()) return {}
  return {
    "tool.execute.before": async (input, output) => {
      emit(toolPayload(input?.tool, output?.args))
    },
    "chat.message": async () => {
      emit(PROMPT_PAYLOAD)
    },
  }
}

// OpenCode 2 loads ONLY `export default { id, setup }`: the tool pulse rides the V2 tool hook and
// the prompt pulse the V2 session "prompt" hook (every admitted user prompt).
export default {
  id: "pak.brain-emit",
  async setup(ctx) {
    if (off()) return
    await ctx.tool.hook("execute.before", async (event) => {
      emit(toolPayload(event?.tool, event?.input))
    })
    await ctx.session.hook("prompt", async () => {
      emit(PROMPT_PAYLOAD)
    })
  },
}
