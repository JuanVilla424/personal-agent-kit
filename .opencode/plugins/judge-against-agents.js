// .opencode/plugins/judge-against-agents.js — the OpenCode side of local/hooks/post-write-judge.sh
// (PostToolUse[Write|Edit] in Claude Code). After a write or an edit lands on disk, it runs THAT
// hook with the same payload shape Claude Code sends, so both engines share one implementation:
// the syntax check on the real file and the semantic judge against AGENTS.md
// (judge_against_agents.py). Whatever the hook reports goes out through console.log.
//
// Advisory and best-effort: it never blocks, never throws into the session, and a missing hook,
// binary or model only means no feedback.
//
// ON by default; OPENCODE_HOOKS_ENABLED=false turns it off (same gate as the guards). PAK_HOOK_RUNNING
// is set inside the judge's own `claude -p`: its writes are never judged again.

import { existsSync } from "node:fs"
import { join } from "node:path"

export const HOOK = join(import.meta.dir, "..", "..", "local", "hooks", "post-write-judge.sh")
const TIMEOUT_MS = 60000

const off = () => process.env.OPENCODE_HOOKS_ENABLED === "false" || Boolean(process.env.PAK_HOOK_RUNNING)

// The feedback of one finished write: the hook's additionalContext, or "" when it has none.
export async function judge(filePath, hook = HOOK) {
  if (!filePath || !existsSync(filePath) || !existsSync(hook)) return ""
  try {
    const proc = Bun.spawn(["bash", hook], {
      stdin: new Blob([JSON.stringify({ tool_input: { file_path: filePath } })]),
      env: { ...process.env }, // the live environment, not the one at startup
      stdout: "pipe",
      stderr: "ignore",
    })
    const timer = setTimeout(() => proc.kill(), TIMEOUT_MS)
    const out = await new Response(proc.stdout).text()
    clearTimeout(timer)
    await proc.exited
    if (!out.trim()) return ""
    return JSON.parse(out)?.hookSpecificOutput?.additionalContext ?? ""
  } catch {
    return ""
  }
}

export const JudgeAgainstAgents = async () => {
  if (off()) return {}
  return {
    "tool.execute.after": async (input, output) => {
      if (input.tool !== "write" && input.tool !== "edit") return
      const feedback = await judge(output?.args?.filePath)
      if (feedback) console.log(feedback)
    },
  }
}

// OpenCode 2 loads ONLY `export default { id, setup }`. V2 → V1: the file tools carry `path`
// where V1 said `filePath`, and only a completed write or edit has a file on disk to judge.
export default {
  id: "pak.judge-against-agents",
  async setup(ctx) {
    if (off()) return
    await ctx.tool.hook("execute.after", async (event) => {
      if (event?.status !== "completed") return
      if (event.tool !== "write" && event.tool !== "edit") return
      const input = event.input && typeof event.input === "object" ? event.input : {}
      const feedback = await judge(input.path ?? input.filePath)
      if (feedback) console.log(feedback)
    })
  },
}
