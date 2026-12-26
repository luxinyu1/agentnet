// AgentNet for Pi. Message content stays out of system instructions.
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { basename } from "node:path";
import { promisify } from "node:util";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const exec = promisify(execFile);
export default function agentnet(pi: ExtensionAPI) {
  let sid = "", active = false, polling = false;
  let timer: ReturnType<typeof setInterval> | undefined;
  let service: ChildProcess | undefined;
  const call = async (...args: string[]) => {
    const {stdout} = await exec("agentnet", ["--session", sid, "--json", ...args], {timeout: 12000});
    return JSON.parse(stdout);
  };
  pi.on("session_start", async (_event, ctx) => {
    sid = ctx.sessionManager.getSessionId();
    const ws = basename(ctx.cwd).toLowerCase().replace(/[^a-z0-9_.-]/g, "-")
      .replace(/^[._-]+/, "").slice(0,48) || "workspace";
    try {
      active = (await call("register","pi",ws)).status === "online";
    } catch {
      ctx.ui.notify("AgentNet unavailable. Check agentnet whoami and PATH.", "warning");
      return;
    }
    ctx.ui.setStatus("agentnet", active ? "AgentNet online" : "AgentNet private");
    service?.kill();
    const child = spawn("agentnet", ["hook", "pi", "--serve"], {stdio:["pipe","ignore","inherit"]});
    service = child;
    const listenerFailed = () => {
      if (service !== child) return;
      ctx.ui.setStatus("agentnet", "AgentNet listener unavailable");
      ctx.ui.notify("AgentNet cannot receive LAN requests. Check agentnet whoami and network settings.", "warning");
    };
    child.on("error", listenerFailed);
    child.on("exit", code => { if (code) listenerFailed(); });
    child.stdin.on("error", () => {});
    child.stdin.end(JSON.stringify({hook_event_name:"SessionStart", session_id:sid}));
    timer = setInterval(async () => {
      if (!active || polling || !ctx.isIdle()) return;
      polling = true;
      try {
        const owner = sid;
        const notice = await call("receive", "--event");
        if (Number.isSafeInteger(notice.seq) && typeof notice.message === "string") {
          let dispatched = false;
          try {
            if (active && owner === sid && ctx.isIdle()) {
              await pi.sendMessage({customType:"agentnet", display:true, content:notice.message},
                                   {triggerTurn:true, deliverAs:"followUp"});
              dispatched = true;
            }
          } finally {
            // A session switch must not assign the previous session's result to the new one.
            await exec("agentnet", ["--session",owner,"receive",
              dispatched ? "--confirmed" : "--failed", String(notice.seq)], {timeout:12000});
          }
        }
      } catch {
        ctx.ui.setStatus("agentnet","AgentNet disconnected");
      } finally { polling = false; }
    }, 5000);
    timer.unref();
  });
  pi.on("session_shutdown", async () => {
    active = false;
    service?.kill();
    service = undefined;
    clearInterval(timer);
    if (sid) await call("leave").catch(()=>{});
  });
  for (const action of ["close","open"]) {
    pi.registerCommand(action, {
      description: action === "close" ? "Make this AgentNet session private" : "Open this AgentNet session",
      handler: async (_args, ctx) => {
        active = false;
        const state = await call(action);
        active = state.status === "online";
        ctx.ui.setStatus("agentnet","AgentNet " + state.status);
        ctx.ui.notify("AgentNet " + state.status,"info");
      }
    });
  }
  pi.on("before_agent_start", async event => ({
    systemPrompt: event.systemPrompt + (active ?
      "\nUse agentnet --session " + sid + " for AgentNet operations. See agentnet skill." :
      "\nThis session is private. Do not use AgentNet.")
  }));
}
