import { invoke } from "@tauri-apps/api/core";

export interface JournalSettings {
  season: string;
  difficulty: string;
  auto_difficulty: boolean;
  s1_display: string;
  door: string;
  floor: string;
  display: string;
  collapsed: boolean;
  auto_enter: boolean;
  preview_position: { x: number; y: number; preset?: "center" | "top_left" | "top_right" | "bottom_left" | "bottom_right" | "custom" };
}
export const defaultJournalSettings: JournalSettings = {
  season: "s0", difficulty: "hard", door: "lf", floor: "1", display: "pure", collapsed: false,
  auto_difficulty: true, s1_display: "pure",
  auto_enter: false, preview_position: { x: 0.5, y: 0.5, preset: "center" },
};
// Engine config.journal uses JournalSettings.from_config names; recognition
// preferences live separately in journal_view so their `difficulty` (hard /
// nightmare) can never be mistaken for the run difficulty (S0 / S1).
export interface JournalRunSettings {
  sec: number;
  loop: number;
  live_snap: boolean;
  stage: "observe" | "dry_run" | "short" | "limited" | "normal";
  map?: string;
  map_difficulty?: string;
  role?: string;
  run_key?: string;
  loadout_items?: string[];
  foreground_wait_sec?: number;
  foreground_wait_poll_sec?: number;
  chapter_sell_enabled?: boolean;
  chapter_sell_interval?: "every" | "every_n";
  chapter_sell_every_n?: number;
  chapter_sell_qualities?: string[];
  chapter_sell_confirm_dialog_probe_enabled?: boolean;
  chapter_sell_move_empty_guard_enabled?: boolean;
  disconnect_guard_enabled?: boolean;
  disconnect_max_reconnects?: number;
  journal_checkin?: boolean;
  journal_rewards?: boolean;
  weekly_cap_stop_enabled?: boolean;
  lobby_preset_check_enabled?: boolean;
  nightingale_emergency_enabled?: boolean;
}
export const defaultJournalRunSettings: JournalRunSettings = {
  sec: 0,
  loop: 1,
  live_snap: false,
  stage: "limited",
  map: "doom_daughter",
  map_difficulty: "novice",
  role: "messenger",
  run_key: "shift",
  loadout_items: ["被遗忘的信仰", "谎言之眼"],
  foreground_wait_sec: 20,
  foreground_wait_poll_sec: 0.5,
  chapter_sell_enabled: false,
  chapter_sell_interval: "every_n",
  chapter_sell_every_n: 5,
  chapter_sell_qualities: ["unique"],
  chapter_sell_confirm_dialog_probe_enabled: false,
  chapter_sell_move_empty_guard_enabled: true,
  disconnect_guard_enabled: true,
  disconnect_max_reconnects: 3,
  journal_checkin: true,
  journal_rewards: false,
  weekly_cap_stop_enabled: false,
  lobby_preset_check_enabled: true,
  nightingale_emergency_enabled: true,
};
export interface JournalMap { index: number; category: string; name: string; floors: Record<string, string>; display: Record<string, string> }
export interface JournalPack { id: string; name: string; version: string; season_id: string; season_name: string; difficulty: string; maps: JournalMap[] }
export interface JournalLibrary { directory: string; packs: JournalPack[]; errors: string[] }
export interface MapImage { packId: string; path: string }
export interface BrowserMap { key: string; index: number; category: string; name: string; image: MapImage }

export function journalDisplay(settings: JournalSettings): string {
  return settings.season === "s1" ? settings.s1_display ?? "pure" : settings.display;
}

// One card per map number; pure/route packages can describe the same map.
export function matchingMaps(packs: JournalPack[], filters: JournalSettings, recognizedKeys?: string[]): BrowserMap[] {
  const maps = new Map<string, BrowserMap>();
  const order = recognizedKeys ? new Map(recognizedKeys.slice(0, 4).map((key, index) => [key, index])) : null;
  for (const pack of packs) {
    if (pack.season_id !== filters.season || pack.difficulty !== filters.difficulty) continue;
    for (const map of pack.maps) {
      const key = `${map.category}:${map.index}`;
      if (order ? !order.has(key) : filters.season !== "s1" && map.category !== filters.door) continue;
      const layers = journalDisplay(filters) === "route" ? map.display : map.floors;
      const path = layers[filters.floor] ?? (filters.season !== "s1" && filters.floor === "b1f" ? layers["3"] : undefined);
      if (!path || maps.has(key)) continue;
      maps.set(key, { key, index: map.index, category: map.category, name: map.name,
        image: { packId: pack.id, path } });
    }
  }
  return [...maps.values()].sort((a, b) => order ? order.get(a.key)! - order.get(b.key)! : a.index - b.index);
}
// Store the desired center relative to the viewport; clamp each image independently.
export function previewPlacement(view: { width: number; height: number }, aspect: number, position: JournalSettings["preview_position"]) {
  const width = Math.max(0, Math.min(view.width - 48, Math.max(0, view.height - 128) * aspect));
  const height = aspect > 0 ? width / aspect : 0;
  const coordinate = (value: number, size: number, image: number) =>
    Math.max(16, Math.min(size - image - 16, (Number.isFinite(value) ? value : 0.5) * size - image / 2));
  return { width, height, x: coordinate(position.x, view.width, width), y: coordinate(position.y, view.height, height) };
}
export interface RecognitionResult { difficulty?: "hard" | "nightmare"; floor?: "1" | "2" | "3"; request_id: string; keys: string[]; preview: string | null; warnings: string[] }
export interface RecognitionContext { season: string; difficulty: string | null; floor: string | null }
export interface RecognitionProgress extends Partial<RecognitionContext> { request_id: string; stage: "capturing" | "difficulty" | "floor" | "locating" | "matching"; completed: number; total: number }
export const journalApi = {
  list: () => invoke<JournalLibrary>("journal_list_packs"),
  choose: () => invoke<string[] | null>("journal_choose_pack_source"),
  import: (sourcePath: string) => invoke<JournalLibrary>("journal_import_pack", { sourcePath }),
  image: (image: MapImage) => invoke<string>("journal_read_image", { packId: image.packId, path: image.path }),
  openDirectory: () => invoke<void>("journal_open_directory"),
  recognize: (requestId: string, filters: JournalSettings, windowHandle?: number) => invoke<RecognitionResult>("journal_recognize", {
    requestId, season: filters.season, difficulty: filters.season === "s0" && filters.auto_difficulty !== false ? "auto" : filters.difficulty,
    display: journalDisplay(filters), windowHandle,
  }),
  cancel: (requestId: string, reason: string) => invoke<void>("journal_cancel_recognition", { requestId, reason }),
};

export async function importJournalPacks(sources: string[], importPack = journalApi.import) {
  let library: JournalLibrary | null = null;
  let imported = 0;
  const errors: string[] = [];
  for (const source of new Set(sources)) {
    try { library = await importPack(source); imported++; }
    catch (reason) { errors.push(`${source}: ${String(reason)}`); }
  }
  return { library, imported, errors };
}

export const JOURNAL_MAPS = [
  { id: "doom_daughter", zh: "厄运之女", en: "Daughter of Doom", unlocked: true, difficulties: ["novice", "easy", "normal", "hard", "nightmare"] },
  { id: "phosphorescence", zh: "磷光症", en: "Phosphorescence", unlocked: false, difficulties: ["normal", "hard", "nightmare"] },
] as const;

export const JOURNAL_DIFFICULTIES: Record<string, { id: string; zh: string; en: string; unlocked: boolean }> = {
  novice: { id: "novice", zh: "新手", en: "Novice", unlocked: true },
  easy: { id: "easy", zh: "简单", en: "Easy", unlocked: false },
  normal: { id: "normal", zh: "普通", en: "Normal", unlocked: false },
  hard: { id: "hard", zh: "困难", en: "Hard", unlocked: false },
  nightmare: { id: "nightmare", zh: "噩梦", en: "Nightmare", unlocked: false },
};

export const JOURNAL_ROLES: Record<string, { id: string; zh: string; en: string; unlocked: boolean }> = {
  sage: { id: "sage", zh: "智者", en: "Sage", unlocked: false },
  protagonist: { id: "protagonist", zh: "主角", en: "Protagonist", unlocked: false },
  messenger: { id: "messenger", zh: "信使", en: "Messenger", unlocked: true },
  hero: { id: "hero", zh: "英雄", en: "Hero", unlocked: false },
  protector: { id: "protector", zh: "庇佑者", en: "Protector", unlocked: false },
};

export const JOURNAL_LOADOUT_ITEMS = [
  { id: "被遗忘的信仰", zh: "被遗忘的信仰", en: "Forgotten Faith", lockedChecked: true, unlocked: true },
  { id: "谎言之眼", zh: "谎言之眼", en: "Eye of Lies", lockedChecked: true, unlocked: true },
  { id: "提神嗅盒", zh: "提神嗅盒", en: "Smelling Salts", lockedChecked: false, unlocked: false },
  { id: "祝祷烟炉", zh: "祝祷烟炉", en: "Blessing Censer", lockedChecked: false, unlocked: false },
  { id: "急救针", zh: "急救针", en: "First Aid Syringe", lockedChecked: false, unlocked: false },
  { id: "庇护者之杖", zh: "庇护者之杖", en: "Protector's Staff", lockedChecked: false, unlocked: false },
  { id: "提灯", zh: "提灯", en: "Lantern", lockedChecked: false, unlocked: false },
  { id: "祝祷铃", zh: "祝祷铃", en: "Blessing Bell", lockedChecked: false, unlocked: false },
] as const;

const RUN_KEY_ALIASES: Record<string, string> = {
  lshift: "shift", rshift: "shift", right: "mouse_right", right_click: "mouse_right", rmb: "mouse_right",
  middle: "mouse_middle", middle_click: "mouse_middle", mmb: "mouse_middle", x1: "mouse_x1", mouse4: "mouse_x1",
  xbutton1: "mouse_x1", x2: "mouse_x2", mouse5: "mouse_x2", xbutton2: "mouse_x2", control: "ctrl", lctrl: "ctrl",
  rctrl: "ctrl", lalt: "alt", ralt: "alt", caps_lock: "capslock", escape: "esc", return: "enter", "~": "`",
};
const RUN_KEY_MOUSE = new Set(["mouse_right", "mouse_middle", "mouse_x1", "mouse_x2"]);
const RUN_KEY_KEYS = new Set([
  ..."abcdefghijklmnopqrstuvwxyz".split(""), ..."0123456789".split(""),
  ...Array.from({ length: 12 }, (_, i) => `f${i + 1}`),
  "esc", "tab", "enter", "space", "shift", "ctrl", "alt", "backspace", "capslock", "`", "-", "=", "[", "]", "\\", ";", "'", ",", ".", "/",
]);
const RUN_KEY_LABELS: Record<string, { "zh-CN": string; "en-US": string }> = {
  mouse_right: { "zh-CN": "鼠标右键", "en-US": "Right Click" }, mouse_middle: { "zh-CN": "鼠标中键", "en-US": "Middle Click" },
  mouse_x1: { "zh-CN": "鼠标侧键 1", "en-US": "Mouse 4" }, mouse_x2: { "zh-CN": "鼠标侧键 2", "en-US": "Mouse 5" },
  shift: { "zh-CN": "Shift", "en-US": "Shift" }, ctrl: { "zh-CN": "Ctrl", "en-US": "Ctrl" }, alt: { "zh-CN": "Alt", "en-US": "Alt" },
  esc: { "zh-CN": "Esc", "en-US": "Esc" }, tab: { "zh-CN": "Tab", "en-US": "Tab" }, enter: { "zh-CN": "Enter", "en-US": "Enter" },
  space: { "zh-CN": "Space", "en-US": "Space" }, backspace: { "zh-CN": "Backspace", "en-US": "Backspace" },
  capslock: { "zh-CN": "CapsLock", "en-US": "CapsLock" }, "`": { "zh-CN": "~ / `", "en-US": "~ / `" },
};

export function normalizeJournalMap(value?: string): string {
  const key = String(value ?? "").trim().toLowerCase();
  return JOURNAL_MAPS.find((item) => item.id === key && item.unlocked)?.id ?? "doom_daughter";
}
export function normalizeJournalDifficulty(mapId: string, value?: string): string {
  const map = JOURNAL_MAPS.find((item) => item.id === mapId && item.unlocked);
  if (!map) return "novice";
  const key = String(value ?? "").trim().toLowerCase();
  const item = JOURNAL_DIFFICULTIES[key];
  return item && item.unlocked && (map.difficulties as readonly string[]).includes(item.id) ? item.id : "novice";
}
export function normalizeJournalRole(value?: string): string {
  const key = String(value ?? "").trim().toLowerCase();
  return Object.values(JOURNAL_ROLES).find((item) => item.id === key && item.unlocked)?.id ?? "messenger";
}
export function normalizeRunKey(value?: string): string {
  const raw = String(value ?? "").trim().toLowerCase();
  const mapped = RUN_KEY_ALIASES[raw] ?? raw;
  return RUN_KEY_MOUSE.has(mapped) || RUN_KEY_KEYS.has(mapped) ? mapped : "shift";
}
export function keyEventToRunKey(event: KeyboardEvent): string | null {
  const code = event.code ?? "", key = event.key ?? "";
  if (code === "Escape" || key === "Escape") return "CANCEL";
  if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
  if (/^Digit[0-9]$/.test(code)) return code.slice(5);
  if (/^F([1-9]|1[0-2])$/.test(code)) return code.toLowerCase();
  const map: Record<string, string> = {
    ShiftLeft: "shift", ShiftRight: "shift", ControlLeft: "ctrl", ControlRight: "ctrl", AltLeft: "alt", AltRight: "alt",
    CapsLock: "capslock", Space: "space", Tab: "tab", Enter: "enter", NumpadEnter: "enter", Backspace: "backspace",
    Backquote: "`", Minus: "-", Equal: "=", BracketLeft: "[", BracketRight: "]", Backslash: "\\", Semicolon: ";", Quote: "'", Comma: ",", Period: ".", Slash: "/",
  };
  if (code && map[code]) return map[code];
  if (key === "Shift") return "shift";
  if (key === "Control") return "ctrl";
  if (key === "Alt") return "alt";
  if (key === "CapsLock") return "capslock";
  if (key === " " || key === "Spacebar") return "space";
  if (key === "Tab") return "tab";
  if (/^F([1-9]|1[0-2])$/i.test(key) || /^[a-zA-Z]$/.test(key)) return key.toLowerCase();
  return /^[0-9]$/.test(key) ? key : null;
}
export function mouseButtonToRunKey(button: number): string | null {
  return button === 2 ? "mouse_right" : button === 1 ? "mouse_middle" : button === 3 ? "mouse_x1" : button === 4 ? "mouse_x2" : null;
}
export function formatRunKey(value: string | undefined, language: "zh-CN" | "en-US"): string {
  const norm = normalizeRunKey(value);
  const label = RUN_KEY_LABELS[norm];
  if (label) return label[language];
  return /^f\d{1,2}$/.test(norm) || /^[a-z0-9]$/.test(norm) ? norm.toUpperCase() : norm ? norm[0].toUpperCase() + norm.slice(1) : "Shift";
}
