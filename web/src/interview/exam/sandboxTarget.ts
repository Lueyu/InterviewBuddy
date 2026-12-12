import type { SandboxStatusResponse } from "../../api/sandbox";

type Devices = Pick<SandboxStatusResponse, "paired_devices" | "online_devices">;

export function onlineTarget(status: Devices | null, selected: string): number | undefined {
  const paired = status?.paired_devices ?? [];
  const id = selected || (paired.length === 1 ? paired[0] : "");
  if (!id || !paired.includes(id) || !status?.online_devices?.includes(id)) return;
  if (/^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id))) return Number(id);
}
