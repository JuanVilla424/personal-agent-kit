// .opencode/plugins/token-check-reminder.js — the OpenCode side of local/hooks/token-check-reminder.sh
// (UserPromptSubmit in Claude Code): on every new user message, the same non-blocking reminder of
// the thresholds in protocols/token-management.md. Like that hook, it cannot see the real token
// usage; it only points the model at the policy.
//
// The text goes out through console.log: pushing a new part into the message breaks OpenCode
// (the part needs ids only OpenCode itself can fill, and the session dies).
//
// ON by default; OPENCODE_HOOKS_ENABLED=false turns it off (same gate as the guards). A run of
// local/scripts/a2a/a2a.py (A2A_RUN=1) keeps it out too: the reminder would land in the stdout the
// delegation reads as its answer.

export const REMINDER =
  "TOKEN CHECK (protocols/token-management.md): if context usage is at 120-150k/200k (60-75%), " +
  "report it and suggest /compact once the current task is done; if it's at 150-170k (75-85%), " +
  "suggest it BEFORE continuing; if it's above 170k (85%+), wait for explicit user confirmation " +
  "before large operations."

const off = () => process.env.OPENCODE_HOOKS_ENABLED === "false" || process.env.A2A_RUN === "1"

export const TokenCheckReminder = async () => {
  if (off()) return {}
  return {
    "chat.message": async () => {
      console.log(REMINDER)
    },
  }
}

// OpenCode 2 loads ONLY `export default { id, setup }`. The V1 "chat.message" (every new user
// message) is the V2 session "prompt" hook (every admitted user prompt).
export default {
  id: "pak.token-check-reminder",
  async setup(ctx) {
    if (off()) return
    await ctx.session.hook("prompt", async () => {
      console.log(REMINDER)
    })
  },
}
