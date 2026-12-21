import { messageLanguage } from "./messageLanguage";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { createPortal } from "react-dom";
import type { Settings } from "./types";
import type { RecognitionView } from "./useJournalRecognition";
import JournalPreviewMap from "./JournalPreviewMap";
import { importJournalPacks, journalApi, journalDisplay, matchingMaps, type JournalLibrary, type JournalSettings, type MapImage } from "./journalData";
import "./journal.css";

const groups = [
  { key: "difficulty", zh: "难度", en: "Difficulty", options: [["hard", "困难", "Hard"], ["nightmare", "噩梦", "Nightmare"]] },
  { key: "door", zh: "门型", en: "Doors", options: [["lf", "左前", "Left / front"], ["rf", "右前", "Right / front"], ["lr", "左右", "Left / right"], ["triple", "三开", "Three doors"]] },
  { key: "floor", zh: "楼层", en: "Floor", options: [["1", "一楼", "1F"], ["2", "二楼", "2F"], ["b1f", "地下室", "Basement"]] },
  { key: "display", zh: "显示", en: "Display", options: [["pure", "纯净", "Base map"], ["route", "速刷", "Route map"]] },
] as const;
const quickFloors = [["b1f", "地下室", "Basement"], ["1", "1F", "1F"], ["2", "2F", "2F"]] as const;
const s1Floors = [["1", "地下1层", "B1"], ["2", "地下2层", "B2"], ["3", "地下3层", "B3"]] as const;
const positions = [["top_left", "左上", "Top left", 0, 0], ["top_right", "右上", "Top right", 1, 0], ["center", "居中", "Center", 0.5, 0.5], ["bottom_left", "左下", "Bottom left", 0, 1], ["bottom_right", "右下", "Bottom right", 1, 1]] as const;

function Thumbnail({ image, name, zh }: { image: MapImage; name: string; zh: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => {
      if (entry.isIntersecting) { setVisible(true); observer.disconnect(); }
    }, { rootMargin: "150px" });
    if (ref.current) observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!visible) return;
    let active = true;
    setUrl(""); setError("");
    journalApi.image(image).then((src) => { if (active) setUrl(src); }).catch((reason) => { if (active) setError(String(reason)); });
    return () => { active = false; };
  }, [visible, image.packId, image.path]);
  return <div ref={ref} className="journal-thumbnail">
    {error ? <p role="alert">{zh ? "图片读取失败" : "Could not read image"}<small>{messageLanguage(error, zh ? "zh-CN" : "en-US")}</small></p>
      : url ? <img src={url} alt={name} onError={() => setError(zh ? "图片格式无效或已损坏" : "Invalid or damaged image")} />
      : <span>{zh ? "正在读取地图…" : "Loading map…"}</span>}
  </div>;
}

export default function Journal({ language, settings: savedSettings, onSettingsChange, onNotice, onLog, recognition, onRecognize, onCancelRecognition, shortcut, floorShortcut }: {
  language: Settings["app"]["language"];
  settings: JournalSettings;
  onSettingsChange: (settings: JournalSettings) => void;
  onNotice: (message: string, error?: boolean) => void;
  onLog: (message: string) => void;
  recognition: RecognitionView;
  onRecognize: () => void;
  onCancelRecognition: (reason?: string) => void;
  shortcut: string;
  floorShortcut: string;
}) {
  const zh = language === "zh-CN";
  const [floor, setFloor] = useState("1");
  const isS1 = savedSettings.season === "s1";
  const settings = useMemo(() => ({ ...savedSettings, floor, collapsed: false, display: journalDisplay(savedSettings), ...(isS1 ? { door: "td" } : {}) }), [savedSettings, floor, isS1]);
  const seasonFloors: readonly (readonly [string, string, string])[] = isS1 ? s1Floors : quickFloors;
  const filterGroups = groups.filter(group => !isS1 || group.key !== "door").map(group => ({ ...group, options: group.key === "floor" && isS1 ? s1Floors : group.options }));
  const [library, setLibrary] = useState<JournalLibrary>({ directory: "", packs: [], errors: [] });
  const hasS1Routes = library.packs.some(pack => pack.season_id === "s1" && pack.difficulty === settings.difficulty && pack.maps.some(map => Object.keys(map.display).length > 0));
  const [busy, setBusy] = useState(true);
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const recognizing = recognition.status === "busy";
  const recognizedKeys = recognition.status === "idle" ? undefined : recognition.result?.keys ?? [];
  const [preview, setPreview] = useState<"closed" | "open" | "closing">("closed");
  const [detailImage, setDetailImage] = useState({ key: "", url: "", error: "" });
  const enterButton = useRef<HTMLButtonElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const previewDialog = useRef<HTMLDialogElement>(null);
  const backButton = useRef<HTMLButtonElement>(null);
  const mapButtons = useRef(new Map<string, HTMLButtonElement>());
  const lastSelected = useRef<string | null>(null);
  const handledResult = useRef<RecognitionView["result"]>(null);
  useEffect(() => {
    if (recognizing) { setSelectedKey(null); setFloor("1"); setPreview("closed"); }
  }, [recognizing]);
  useEffect(() => {
    if (!document.hasFocus() || preview !== "closed") return;
    if (selectedKey !== null) { lastSelected.current = selectedKey; backButton.current?.focus(); }
    else if (lastSelected.current !== null) { mapButtons.current.get(lastSelected.current)?.focus(); lastSelected.current = null; }
  }, [selectedKey]);
  useEffect(() => {
    if (!isS1 && savedSettings.door === "td") onSettingsChange({ ...savedSettings, door: "lf" });
  }, [isS1, savedSettings, onSettingsChange]);
  useEffect(() => {
    let active = true;
    journalApi.list().then((data) => { if (active) setLibrary(data); })
      .catch((reason) => { if (active) onNotice(String(reason), true); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, []);
  const seasons = useMemo(() => {
    const names = new Map(library.packs.map((pack) => [pack.season_id, pack.season_name || pack.season_id]));
    if (!names.has(settings.season)) names.set(settings.season, settings.season === "s0" ? (zh ? "S0 厄运之女" : "S0 Lady of Misfortune") : settings.season);
    return [...names];
  }, [library.packs, settings.season, zh]);
  const maps = useMemo(() => matchingMaps(library.packs, settings, recognizedKeys), [library.packs, settings, recognizedKeys]);
  useEffect(() => {
    if (busy || recognition.status !== "done" || !recognition.result || handledResult.current === recognition.result) return;
    handledResult.current = recognition.result;
    const detectedFloor = isS1 ? recognition.result.floor : "1";
    if (!detectedFloor) return;
    setFloor(detectedFloor);
    if (!settings.auto_enter || document.querySelector("dialog:modal:not(.journal-full-preview)")) return;
    const first = matchingMaps(library.packs, { ...settings, floor: detectedFloor }, recognition.result.keys)[0];
    if (first) {
      setSelectedKey(first.key); setPreview("open");
      onLog(zh ? `识图完成，自动进入第一候选：${first.key}` : `Recognition complete; automatically opened first candidate: ${first.key}`);
    }
  }, [busy, recognition.status, recognition.result, library.packs, settings]);
  const selectedMap = maps.find((map) => map.key === selectedKey);
  const availableFloors = useMemo(() => new Set(seasonFloors.filter(([floor]) =>
    !(floor === "b1f" && settings.difficulty === "hard") &&
    matchingMaps(library.packs, { ...settings, floor }, recognizedKeys).some((map) => map.key === selectedKey)
  ).map(([floor]) => floor)), [library.packs, settings, selectedKey, recognizedKeys]);
  useEffect(() => {
    const cycle = () => {
      if (preview !== "open" || !selectedKey || recognizing || document.querySelector("dialog:modal:not(.journal-full-preview)")) return;
      const floors = seasonFloors.map(([value]) => value).filter(value => availableFloors.has(value));
      if (floors.length) {
        const next = floors[(floors.indexOf(floor as typeof floors[number]) + 1) % floors.length];
        setFloor(next);
        onLog(zh ? `地图楼层切换：${next}` : `Map floor changed: ${next}`);
      }
    };
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key.toUpperCase() !== floorShortcut.toUpperCase() || event.repeat || event.defaultPrevented ||
          event.ctrlKey || event.altKey || event.metaKey || event.shiftKey ||
          target?.closest("input, textarea, select, [contenteditable='true']")) return;
      cycle();
    };
    window.addEventListener("keydown", onKey);
    let disposed = false;
    const subscription = isTauri() ? listen("journal-floor-shortcut", () => { if (!disposed) cycle(); }) : null;
    void subscription?.catch(reason => { if (!disposed) onNotice(String(reason), true); });
    return () => { disposed = true; window.removeEventListener("keydown", onKey); void subscription?.then(stop => stop()).catch(() => {}); };
  }, [selectedKey, recognizing, availableFloors, floor, zh, preview, floorShortcut]);
  const mapName = (map: typeof maps[number]) => {
    const name = map.name || (zh ? `地图 ${map.index}` : `Map ${map.index}`);
    const door = groups[1].options.find(([value]) => value === map.category)?.[zh ? 1 : 2] || map.category;
    return recognizedKeys && !isS1 ? `${door} · ${name}` : name;
  };
  const selectedName = selectedMap ? mapName(selectedMap) : (zh ? "地图" : "Map");
  const detailKey = selectedMap ? `${selectedMap.image.packId}:${selectedMap.image.path}` : "";
  const detailUrl = detailImage.key === detailKey ? detailImage.url : "";
  const detailError = detailImage.key === detailKey ? detailImage.error : "";
  useEffect(() => {
    if (!selectedMap) return;
    let active = true;
    setDetailImage({ key: detailKey, url: "", error: "" });
    journalApi.image(selectedMap.image)
      .then((url) => { if (active) setDetailImage({ key: detailKey, url, error: "" }); })
      .catch((reason) => { if (active) setDetailImage({ key: detailKey, url: "", error: String(reason) }); });
    return () => { active = false; };
  }, [detailKey]);
  useEffect(() => {
    if (selectedKey === null) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented && !event.repeat && preview === "closed" && !document.querySelector(":modal")) {
        event.preventDefault(); setSelectedKey(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedKey, preview]);
  useEffect(() => {
    if (preview === "closed") return;
    const dialog = previewDialog.current;
    if (dialog && !dialog.open) dialog.showModal();
    if (document.hasFocus()) closeButton.current?.focus();
    return () => { dialog?.close(); if (document.hasFocus()) enterButton.current?.focus(); };
  }, [preview !== "closed"]);
  useEffect(() => {
    if (preview !== "closing") return;
    const timer = window.setTimeout(() => setPreview("closed"), window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 240);
    return () => window.clearTimeout(timer);
  }, [preview]);
  const liveContext = recognizing || recognition.status === "error" || (recognition.status === "done" && !recognition.result?.keys.length) ? recognition.context : null;
  const unknown = recognizing ? (zh ? "识别中" : "Detecting") : (zh ? "未确定" : "Unknown");
  const summary = liveContext ? [
    seasons.find(([id]) => id === liveContext.season)?.[1] ?? liveContext.season,
    groups[0].options.find(([value]) => value === liveContext.difficulty)?.[zh ? 1 : 2] ?? (zh ? `难度${unknown}` : `Difficulty: ${unknown}`),
    (liveContext.season === "s1" ? s1Floors : groups[2].options).find(([value]) => value === liveContext.floor)?.[zh ? 1 : 2] ?? (zh ? `楼层${unknown}` : `Floor: ${unknown}`),
    groups[3].options.find(([value]) => value === settings.display)?.[zh ? 1 : 2],
  ].join(" · ") : [seasons.find(([id]) => id === settings.season)?.[1], ...filterGroups.filter(group => !recognizedKeys || group.key !== "door").map((group) => group.options.find(([value]) => value === settings[group.key])?.[zh ? 1 : 2])].join(" · ");
  const previewCaption = recognition.previewKind === "full"
    ? (recognizing ? (zh ? "已截图，正在分析…" : "Captured; analyzing…") : (zh ? "本次完整截图" : "Captured game window"))
    : (recognizing ? (zh ? "正在核对地图区域" : "Checking the map region") : (zh ? "本次地图区域" : "Captured map region"));
  const change = (patch: Partial<JournalSettings>) => {
    if (recognizing || Object.keys(patch).some(key => key !== "floor")) onCancelRecognition("filters_changed");
    if (patch.season || patch.difficulty || patch.door) setSelectedKey(null);
    const next = { ...settings, ...patch };
    if (patch.season || (next.season !== "s1" && next.difficulty === "hard" && ["b1f", "3"].includes(next.floor))) next.floor = "1";
    setFloor(next.floor);
    if (Object.keys(patch).some((key) => key !== "floor")) {
      const savedPatch = isS1 && patch.display ? { ...patch, display: savedSettings.display, s1_display: patch.display } : patch;
      onSettingsChange({ ...savedSettings, ...savedPatch, floor: "1", collapsed: false });
    }
  };
  const floorSwitch = () => <div className="journal-floor-switch" role="group" aria-label={zh ? "切换地图楼层" : "Switch map floor"}>
    {seasonFloors.map(([floor, chinese, english]) => <button key={floor} type="button" disabled={!availableFloors.has(floor)} aria-pressed={settings.floor === floor} className={settings.floor === floor ? "primary" : ""} title={!availableFloors.has(floor) ? (zh ? "当前地图没有此楼层" : "This floor is unavailable for this map") : undefined} onClick={() => change({ floor })}>{zh ? chinese : english}</button>)}
  </div>;
  async function reload() {
    onCancelRecognition(); setSelectedKey(null);
    setBusy(true);
    try { setLibrary(await journalApi.list()); } catch (reason) { onNotice(String(reason), true); } finally { setBusy(false); }
  }
  async function importPack() {
    onCancelRecognition(); setSelectedKey(null);
    setBusy(true);
    try {
      const sources = await journalApi.choose();
      if (!sources?.length) return;
      const result = await importJournalPacks(sources);
      if (result.library) setLibrary(result.library);
      const summary = zh ? `已导入 ${result.imported} 个地图包，失败 ${result.errors.length} 个。` : `Imported ${result.imported} map packs; ${result.errors.length} failed.`;
      onNotice([summary, ...result.errors].join("\n"), result.errors.length > 0);
    } catch (reason) { onNotice(String(reason), true); } finally { setBusy(false); }
  }
  const [openMenu, setOpenMenu] = useState<string | null>(null);
  const menuBar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!openMenu) return;
    const onDown = (event: MouseEvent) => {
      if (!menuBar.current?.contains(event.target as Node)) setOpenMenu(null);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenu(null);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [openMenu]);
  const difficultyOptions = [
    ...(isS1 ? [] : [{ key: "auto", label: zh ? "自动" : "Auto", selected: settings.auto_difficulty !== false, disabled: false }]),
    ...groups[0].options.map(([value, chinese, english]) => ({
      key: value,
      label: zh ? chinese : english,
      selected: settings.difficulty === value && (isS1 || settings.auto_difficulty === false),
      disabled: false,
    })),
  ];
  const toolbarMenus = [
    {
      key: "season",
      label: zh ? "赛季" : "Season",
      value: seasons.find(([id]) => id === settings.season)?.[1] ?? settings.season,
      options: seasons.map(([id, name]) => ({ key: id, label: name, selected: id === settings.season, disabled: false })),
      note: "",
    },
    {
      key: "difficulty",
      label: zh ? "难度" : "Difficulty",
      value: difficultyOptions.find((item) => item.selected)?.label ?? "",
      options: difficultyOptions,
      note: "",
    },
    ...filterGroups.filter((group) => group.key !== "difficulty").map((group) => {
      const key = group.key;
      return {
        key,
        label: zh ? group.zh : group.en,
        value: group.options.find(([value]) => value === settings[key])?.[zh ? 1 : 2] ?? "",
        options: group.options
          .filter(([value]) => !(key === "floor" && value === "b1f" && settings.difficulty === "hard"))
          .map(([value, chinese, english]) => ({
            key: value,
            label: zh ? chinese : english,
            selected: settings[key] === value,
            disabled: isS1 && !hasS1Routes && key === "display" && value === "route",
          })),
        note: isS1 && !hasS1Routes && key === "display"
          ? (zh ? "导入此难度的速刷地图包后可用" : "Import a route-map pack for this difficulty")
          : "",
      };
    }),
  ];
  const selectMenu = (key: string, value: string) => {
    if (key === "season") change({ season: value });
    else if (key === "difficulty") change(value === "auto" ? { auto_difficulty: true } : { difficulty: value as JournalSettings["difficulty"], auto_difficulty: false });
    else if (key === "door") change({ door: value as JournalSettings["door"] });
    else if (key === "floor") change({ floor: value });
    else if (key === "display") change({ display: value as JournalSettings["display"] });
  };
  return <div className="journal">
    {library.errors.length > 0 && <details className="journal-error"><summary>{zh ? "部分地图包读取失败" : "Some map packs could not be read"}</summary>{library.errors.map((item, index) => <p key={index}>{messageLanguage(item, language)}</p>)}</details>}
    <div className="journal-toolbar" ref={menuBar}>
      <div className="journal-menus">
        {toolbarMenus.map((menu) => <div key={menu.key} className={`journal-menu${openMenu === menu.key ? " is-open" : ""}`}>
          <button type="button" className="journal-menu-trigger" aria-haspopup="true" aria-expanded={openMenu === menu.key} onClick={() => setOpenMenu(openMenu === menu.key ? null : menu.key)}>
            <span className="journal-menu-label">{menu.label}</span>
            <span className="journal-menu-value">{menu.value}</span>
            <i className="journal-menu-caret" aria-hidden="true" />
          </button>
          {openMenu === menu.key && <div className="journal-menu-pop" role="menu">
            {menu.options.map((option) => <button key={option.key} type="button" role="menuitemradio" aria-checked={option.selected} disabled={option.disabled} className={`journal-menu-option${option.selected ? " is-selected" : ""}`} onClick={() => { setOpenMenu(null); selectMenu(menu.key, option.key); }}>
              <span>{option.label}</span>
              {option.selected && <span className="journal-menu-tick" aria-hidden="true">✓</span>}
            </button>)}
            {menu.note && <p className="journal-menu-note">{menu.note}</p>}
          </div>}
        </div>)}
      </div>
      <div className="journal-toolbar-actions">
        <label className="journal-auto-enter setting-toggle" title={zh ? "识别后自动打开最匹配地图" : "Open the best match after recognition"}>
          <span>{zh ? "自动进入" : "Auto open"}</span>
          <input type="checkbox" role="switch" checked={settings.auto_enter} onChange={event => onSettingsChange({ ...savedSettings, auto_enter: event.target.checked })} />
        </label>
        <div className={`journal-menu journal-menu-more${openMenu === "more" ? " is-open" : ""}`}>
          <button type="button" className="journal-more-trigger" aria-haspopup="true" aria-expanded={openMenu === "more"} aria-label={zh ? "更多地图操作" : "More map actions"} onClick={() => setOpenMenu(openMenu === "more" ? null : "more")}>⋯</button>
          {openMenu === "more" && <div className="journal-menu-pop journal-menu-pop-end" role="menu">
            <button type="button" role="menuitem" className="journal-menu-option" disabled={busy} onClick={() => { setOpenMenu(null); void importPack(); }}>{zh ? "导入地图包" : "Import map packs"}</button>
            <button type="button" role="menuitem" className="journal-menu-option" disabled={busy} onClick={() => { setOpenMenu(null); void reload(); }}>{zh ? "刷新地图" : "Refresh maps"}</button>
            <button type="button" role="menuitem" className="journal-menu-option" onClick={() => { setOpenMenu(null); void journalApi.openDirectory().catch((reason) => onNotice(String(reason), true)); }}>{zh ? "打开地图目录" : "Open map folder"}</button>
            {library.directory && <p className="journal-menu-path">{library.directory}</p>}
          </div>}
        </div>
      </div>
    </div>
    <section className="panel journal-viewer" aria-label={zh ? "地图浏览" : "Map viewer"} aria-busy={busy}>
        {recognition.status !== "idle" && <div className="journal-recognition">
          <div className="journal-recognition-heading"><h2>{isS1 ? (recognition.context?.floor ? (zh ? `地下${recognition.context.floor}层识图结果` : `B${recognition.context.floor} matches`) : (zh ? "当前楼层识图结果" : "Current-floor matches")) : (zh ? "一楼识图结果" : "First-floor matches")}</h2>
            <div className="journal-options">{recognizing
              ? <button type="button" onClick={() => onCancelRecognition()}>{zh ? "取消识别" : "Cancel recognition"}</button>
              : <><button type="button" onClick={onRecognize}>{zh ? "重新识别" : "Recognize again"}</button><button type="button" onClick={() => { setSelectedKey(null); onCancelRecognition(); }}>{zh ? "返回全部地图" : "Show all maps"}</button></>}
            </div>
          </div>
          <p role="status">{recognizing
            ? ({ capturing: recognition.preview ? (zh ? "正在分析截图…" : "Analyzing capture…") : (zh ? "正在截图…" : "Capturing…"), difficulty: zh ? "正在判断地图难度…" : "Detecting difficulty…", floor: zh ? "正在判断地图楼层…" : "Detecting floor…", locating: zh ? "正在定位地图…" : "Locating the map…", matching: zh ? "正在匹配地图…" : "Matching maps…" }[recognition.progress?.stage ?? "capturing"])
              + (recognition.progress?.total ? ` ${recognition.progress.completed} / ${recognition.progress.total}` : "")
            : messageLanguage(recognition.error, language) || (recognition.result?.keys.length
              ? (recognition.result.keys.length > 1 ? (zh ? "按匹配顺序最多显示 4 张候选，请核对；也可继续探索后重新识别。" : "Up to 4 candidates in matching order. Check a map, or explore further and recognize again.") : (zh ? "点击候选查看地图；楼层按钮只切换看图。" : "Choose the candidate to view it; floor buttons only change the view."))
              : (isS1 ? (zh ? "未找到匹配地图，请确认难度并在地下1至3层打开完整地图后重试。" : "No matching map. Check the difficulty and open the full B1, B2 or B3 map before retrying.") : (zh ? "未找到匹配地图，请在一楼打开地图后重试。" : "No matching map. Open the first-floor map in the game and try again.")))}</p>
          {!!recognition.result?.warnings.length && <details><summary>{zh ? "部分识别图片不可用" : "Some recognition images are unavailable"}</summary>{recognition.result.warnings.map((warning, index) => <p key={index}>{messageLanguage(warning, language)}</p>)}</details>}
          {recognition.result?.preview && <details className="journal-region-preview"><summary>{zh ? "查看识别区域" : "View recognized region"}</summary><img src={recognition.result.preview} alt={zh ? "本次识别使用的游戏地图区域" : "Game map region used for this recognition"} /></details>}
        </div>}
        {busy ? <div className="empty journal-empty">{zh ? "正在读取地图包…" : "Loading map packs…"}</div>
          : liveContext && recognition.preview ? <figure className="journal-matching-preview"><img src={recognition.preview} alt={recognition.previewKind === "full" ? (zh ? "本次捕获的完整游戏画面" : "Full game window captured for this recognition") : (zh ? "本次识别使用的游戏地图区域" : "Game map region used for this recognition")} /><figcaption>{previewCaption}</figcaption></figure>
          : selectedKey !== null ? <div className="journal-detail" key={`detail:${selectedKey}`}>
            <button ref={backButton} type="button" className="journal-back" onClick={() => setSelectedKey(null)}>{zh ? "‹ 返回列表" : "‹ Back to list"}</button>
            {!selectedMap ? <p>{zh ? "当前楼层或显示模式暂无此地图。" : "This map is unavailable for the selected floor or display mode."}</p>
              : detailError ? <p role="alert">{zh ? "图片读取失败：" : "Could not read image: "}{messageLanguage(detailError, language)}</p>
              : detailUrl ? <img key={detailKey} src={detailUrl} alt={selectedName} onError={() => setDetailImage({ key: detailKey, url: "", error: zh ? "图片格式无效或已损坏" : "Invalid or damaged image" })} />
              : <p>{zh ? "正在读取地图…" : "Loading map…"}</p>}
          </div>
          : maps.length ? <div className="journal-grid" key={`${settings.season}:${settings.difficulty}:${settings.door}:${settings.floor}:${settings.display}`}>{maps.map((map, index) => {
            const name = mapName(map);
            return <button ref={element => {if (element) mapButtons.current.set(map.key, element); else mapButtons.current.delete(map.key);}} type="button" className="journal-map" style={{ "--map-delay": `${Math.min(index, 7) * 35}ms` } as CSSProperties} key={`${map.key}:${map.image.path}`} onClick={() => setSelectedKey(map.key)} aria-label={zh ? `查看${name}` : `View ${name}`}><Thumbnail image={map.image} name={name} zh={zh} /><span className="journal-map-name">{name}</span></button>;
          })}</div>
          : recognizedKeys ? <div className="empty journal-empty"><p>{recognizing ? (zh ? "正在读取游戏地图，请稍候。" : "Reading the game map. Please wait.") : (zh ? "没有可显示的候选，可重新识别或返回全部地图。" : "No candidates to display. Recognize again or show all maps.")}</p></div>
          : <div className="empty journal-empty"><span className="journal-empty-icon" aria-hidden="true">▤</span><h3>{zh ? "当前组合暂无地图" : "No maps in this group"}</h3><p>{zh ? "请导入地图包，或选择其他赛季、难度、门型及楼层。" : "Import a map pack or choose another season, difficulty, door type or floor."}</p></div>}
        <footer className={`journal-footer${selectedKey !== null ? " journal-detail-footer" : ""}`} aria-live="polite">
          <div>
            <span>{recognizing ? (zh ? "识别中，候选尚未确定" : "Recognition in progress; candidates are not final") : selectedKey !== null ? selectedName : zh ? `当前组合共 ${maps.length} 张地图` : `${maps.length} maps in this group`}</span>
            <small>{liveContext ? summary : `${shortcut} ${zh ? "识别一楼" : "recognize 1F"} · ${floorShortcut} ${zh ? "切换楼层" : "switch floor"}`}</small>
          </div>
          {selectedKey !== null
            ? <div className="journal-detail-actions">{floorSwitch()}<button ref={enterButton} type="button" className="primary" disabled={!detailUrl || !!detailError || !selectedMap} onClick={() => setPreview("open")}>{zh ? "进入地图" : "Enter map"}</button></div>
            : <div className="journal-detail-actions">{recognizing
              ? <button type="button" onClick={() => onCancelRecognition()}>{zh ? "取消识别" : "Cancel recognition"}</button>
              : <button type="button" className="primary" disabled={busy} onClick={onRecognize}>{isS1 ? (zh ? "识别当前楼层" : "Recognize floor") : (zh ? "识别一楼地图" : "Recognize 1F")}</button>}</div>}
        </footer>
      </section>
    {preview !== "closed" && createPortal(<dialog ref={previewDialog} className={`journal-full-preview${preview === "closing" ? " is-closing" : ""}`} aria-label={zh ? `${selectedName}全窗口预览` : `${selectedName} full-window preview`} onCancel={event => {event.preventDefault(); setPreview("closing");}}>
      {detailUrl ? <JournalPreviewMap key={detailKey} src={detailUrl} name={selectedName} zh={zh} position={settings.preview_position}
        onPositionChange={preview_position => onSettingsChange({ ...savedSettings, preview_position: {...preview_position, preset: "custom"} })}
        onError={() => setDetailImage({ key: detailKey, url: "", error: zh ? "图片格式无效或已损坏" : "Invalid or damaged image" })} />
        : <p className="journal-preview-status" role={detailError ? "alert" : "status"}>{messageLanguage(detailError, language) || (zh ? "正在读取地图…" : "Loading map…")}</p>}
      <div className="journal-preview-floors">{floorSwitch()}</div>
      <div className="journal-preview-positions journal-floor-switch" role="group" aria-label={zh ? "地图位置" : "Map position"}>{positions.map(([preset, label, english, x, y]) => <button key={preset} type="button" disabled={!detailUrl}
        className={(settings.preview_position.preset ?? (settings.preview_position.x === 0.5 && settings.preview_position.y === 0.5 ? "center" : "custom")) === preset ? "primary" : undefined}
        aria-pressed={(settings.preview_position.preset ?? (settings.preview_position.x === 0.5 && settings.preview_position.y === 0.5 ? "center" : "custom")) === preset}
        onClick={() => onSettingsChange({...savedSettings, preview_position: {x, y, preset}})}>{zh ? label : english}</button>)}</div>
      <button ref={closeButton} type="button" className="journal-preview-close" aria-label={zh ? "退出全窗口预览" : "Exit full-window preview"} title={zh ? "退出预览（Esc）" : "Exit preview (Esc)"} onClick={() => setPreview("closing")}>×</button>
    </dialog>, document.body)}
  </div>;
}
