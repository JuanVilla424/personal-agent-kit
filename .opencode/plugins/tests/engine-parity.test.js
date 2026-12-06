// The OpenCode plugins that hand their work to a Claude Code hook (brain-emit, judge-against-agents)
// and the token reminder: each one reaches the same hook with the payload Claude Code would send.
import { test, expect, afterEach, afterAll, spyOn } from "bun:test"
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from "fs"
import { tmpdir } from "os"
import { join } from "path"

import { toolPayload, emit, PROMPT_PAYLOAD, HOOK as BRAIN_HOOK, BrainEmit } from "../brain-emit.js"
import { judge, HOOK as JUDGE_HOOK, JudgeAgainstAgents } from "../judge-against-agents.js"
import tokenCheck, { REMINDER, TokenCheckReminder } from "../token-check-reminder.js"

const sandbox = mkdtempSync(join(tmpdir(), "engine-parity-"))
const ORIGINAL = { ...process.env }
afterEach(() => {
  for (const key of ["OPENCODE_HOOKS_ENABLED", "A2A_RUN", "PAK_HOOK_RUNNING"]) {
    if (ORIGINAL[key] === undefined) delete process.env[key]
    else process.env[key] = ORIGINAL[key]
  }
})
afterAll(() => rmSync(sandbox, { recursive: true, force: true }))

// A stand-in hook: records the payload it got on stdin, and prints `reply`.
function fakeHook(name, reply = "") {
  const record = join(sandbox, name + ".json")
  const hook = join(sandbox, name + ".sh")
  writeFileSync(hook, `cat > '${record}'\nprintf '%s' '${reply}'\n`)
  return { hook, record }
}

async function waitFor(path) {
  for (let i = 0; i < 200 && !existsSync(path); i++) await Bun.sleep(10)
  for (let i = 0; i < 50 && !readFileSync(path, "utf8"); i++) await Bun.sleep(10)
  return JSON.parse(readFileSync(path, "utf8"))
}

test("the plugins point at the real Claude Code hooks", () => {
  expect(existsSync(BRAIN_HOOK)).toBe(true)
  expect(existsSync(JUDGE_HOOK)).toBe(true)
})

test("brain-emit: OpenCode tools become the Claude Code PreToolUse payload", () => {
  expect(toolPayload("shell", { command: "git status" })).toEqual({
    hook_event_name: "PreToolUse",
    tool_name: "Bash",
    tool_input: { command: "git status" },
  })
  expect(toolPayload("write", { path: "/x/a.py", content: "" }).tool_input.file_path).toBe("/x/a.py")
  expect(toolPayload("edit", { filePath: "/x/b.py" }).tool_input.file_path).toBe("/x/b.py")
  expect(toolPayload("memory_memory_add", { text: "t" }).tool_name).toBe("memory_memory_add")
  expect(toolPayload(undefined, null)).toEqual({ hook_event_name: "PreToolUse", tool_name: "", tool_input: {} })
})

test("brain-emit: the payload reaches the hook, and a missing hook is a no-op", async () => {
  expect(emit(PROMPT_PAYLOAD, join(sandbox, "absent.py"))).toBe(false)
  // a python stand-in for brain-emit.py: same stdin contract
  const record = join(sandbox, "brain.json")
  const hook = join(sandbox, "brain.py")
  writeFileSync(hook, `import sys\nopen(${JSON.stringify(record)}, "w").write(sys.stdin.read())\n`)
  expect(emit(PROMPT_PAYLOAD, hook)).toBe(true)
  expect(await waitFor(record)).toEqual({ hook_event_name: "UserPromptSubmit" })
})

test("brain-emit: the V1 factory emits on tools and prompts, and is off with the gate", async () => {
  const hooks = await BrainEmit()
  expect(Object.keys(hooks).sort()).toEqual(["chat.message", "tool.execute.before"])
  process.env.OPENCODE_HOOKS_ENABLED = "false"
  expect(await BrainEmit()).toEqual({})
})

test("judge-against-agents: the hook gets the Claude Code payload and its feedback comes back", async () => {
  const target = join(sandbox, "a.py")
  writeFileSync(target, "print('x')\n")
  const reply = JSON.stringify({ hookSpecificOutput: { additionalContext: "AGENTS.md JUDGE: fix it" } })
  const { hook, record } = fakeHook("judge", reply)
  expect(await judge(target, hook)).toBe("AGENTS.md JUDGE: fix it")
  expect(await waitFor(record)).toEqual({ tool_input: { file_path: target } })
})

test("judge-against-agents: no file, no hook, no feedback or a broken reply → silence", async () => {
  const target = join(sandbox, "b.py")
  writeFileSync(target, "x = 1\n")
  expect(await judge(undefined)).toBe("")
  expect(await judge(join(sandbox, "missing.py"))).toBe("")
  expect(await judge(target, join(sandbox, "missing.sh"))).toBe("")
  expect(await judge(target, fakeHook("quiet").hook)).toBe("")
  expect(await judge(target, fakeHook("broken", "not json").hook)).toBe("")
})

test("judge-against-agents: only write and edit are judged; off with the gate or inside the judge", async () => {
  const log = spyOn(console, "log").mockImplementation(() => {})
  try {
    const after = (await JudgeAgainstAgents())["tool.execute.after"]
    await after({ tool: "read" }, { args: { filePath: "/etc/hostname" } })
    await after({ tool: "write" }, { args: { filePath: join(sandbox, "missing.py") } })
    expect(log).not.toHaveBeenCalled()
  } finally {
    log.mockRestore()
  }
  process.env.OPENCODE_HOOKS_ENABLED = "false"
  expect(await JudgeAgainstAgents()).toEqual({})
  delete process.env.OPENCODE_HOOKS_ENABLED
  process.env.PAK_HOOK_RUNNING = "1"
  expect(await JudgeAgainstAgents()).toEqual({})
})

test("token-check-reminder: prints the reminder on every prompt; off with the gate or in an A2A run", async () => {
  const log = spyOn(console, "log").mockImplementation(() => {})
  try {
    await (await TokenCheckReminder())["chat.message"]()
    let prompt
    await tokenCheck.setup({ session: { hook: async (_name, callback) => (prompt = callback) } })
    await prompt({})
    expect(log.mock.calls).toEqual([[REMINDER], [REMINDER]])
  } finally {
    log.mockRestore()
  }
  expect(REMINDER).toContain("protocols/token-management.md")
  process.env.A2A_RUN = "1"
  expect(await TokenCheckReminder()).toEqual({})
  delete process.env.A2A_RUN
  process.env.OPENCODE_HOOKS_ENABLED = "false"
  expect(await TokenCheckReminder()).toEqual({})
})
