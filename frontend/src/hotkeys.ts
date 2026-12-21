import type { EngineState } from "./types";

export const DEFAULT_HOTKEYS = {
  start: "Ctrl+Alt+J",
  stop: "Ctrl+Alt+K",
  overlay_toggle: "Ctrl+Alt+O",
  overlay_toggle_enabled: true,
} as const;

export type HotkeyAction = "start" | "stop";

export type HotkeyValues = {
  start?: string;
  stop?: string;
  overlay_toggle?: string;
};

/** Case/space-insensitive comparison used by the settings-page warning. */
export function normalizeHotkey(value: string | undefined | null): string {
  return (value ?? "").trim().toLowerCase();
}

/** True when the overlay shortcut is saved with the same combination as
 *  start/stop. The settings page only warns; saving stays allowed. */
export function overlayHotkeyConflict(hotkeys: HotkeyValues | undefined): boolean {
  const overlay = normalizeHotkey(hotkeys?.overlay_toggle);
  if (!overlay) return false;
  return overlay === normalizeHotkey(hotkeys?.start) || overlay === normalizeHotkey(hotkeys?.stop);
}

/**
 * The engine command for a global shortcut. Rust only reports the action; the
 * task selected on the Tasks page lives here so it has one source of truth.
 *
 * `stopped` is treated like `idle`: the existing start_task command already
 * starts the automation service, which keeps "one key starts the run" true
 * before the dashboard was used.
 */
export function hotkeyCommand(
  action: HotkeyAction,
  status: EngineState | string,
  selectedTask = "journal",
): Record<string, unknown> | null {
  if (action === "start") {
    if (status === "paused") return { type: "resume_task" };
    if (status === "idle" || status === "stopped")
      return { type: "start_task", task: selectedTask || "journal" };
    return null;
  }
  return status === "running" || status === "paused" ? { type: "stop_task" } : null;
}

