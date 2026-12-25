/**
 * 只读调查扩展：用 tool_call 拦截所有写工具和非白名单命令。
 * 只加载 read、grep、find、ls、bash，其中 bash 还要通过只读命令白名单。
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { checkBashCommand, checkToolCall } from "./readonly-policy.mjs";

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    const toolName = String(event.toolName ?? "");
    if (toolName === "bash") {
      const command = (event.input as { command?: unknown } | undefined)?.command;
      if (typeof command !== "string") {
        return { block: true, reason: "只读模式要求命令字符串" };
      }
      const result = checkBashCommand(command);
      if (!result.allowed) {
        return { block: true, reason: `只读模式拦截：${result.reason}` };
      }
      return;
    }

    const result = checkToolCall(toolName, event.input);
    if (!result.allowed) {
      return { block: true, reason: `只读模式拦截：${result.reason}` };
    }
  });
}
