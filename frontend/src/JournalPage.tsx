import { useEffect, useState } from "react";
import Journal from "./Journal";
import JournalRuns from "./JournalRuns";
import type { RecognitionView } from "./useJournalRecognition";
import type { JournalSettings } from "./journalData";
import type { JournalTaskProgress, Settings, TaskItem } from "./types";

export default function JournalPage({
  language,
  settings,
  onSettingsChange,
  onNotice,
  onLog,
  recognition,
  onRecognize,
  onCancelRecognition,
  shortcut,
  floorShortcut,
  journalEvent,
  journalStatus,
  onCommand,
}: {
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
  journalEvent: JournalTaskProgress | null;
  journalStatus: TaskItem["status"];
  onCommand: (label: string, command: Record<string, unknown>) => Promise<boolean>;
}) {
  const zh = language === "zh-CN";
  const [tab, setTab] = useState<"runs" | "maps">("runs");
  useEffect(() => {
    if (recognition.status !== "idle") setTab("maps");
  }, [recognition.status]);
  return <div className="journal-page">
    <div className="journal-tabs" role="tablist" aria-label={zh ? "加页手记视图" : "Journal views"}>
      <button type="button" role="tab" aria-selected={tab === "runs"}
        className={`journal-tab${tab === "runs" ? " is-active" : ""}`}
        onClick={() => setTab("runs")}>{zh ? "跑局记录" : "Runs"}</button>
      <button type="button" role="tab" aria-selected={tab === "maps"}
        className={`journal-tab${tab === "maps" ? " is-active" : ""}`}
        onClick={() => setTab("maps")}>{zh ? "地图辅助" : "Map helper"}</button>
    </div>
    {tab === "runs"
      ? <JournalRuns language={language} event={journalEvent} status={journalStatus}
          onCommand={onCommand} onNotice={onNotice} />
      : <Journal language={language} settings={settings} onSettingsChange={onSettingsChange}
          onNotice={onNotice} onLog={onLog} recognition={recognition}
          onRecognize={onRecognize} onCancelRecognition={onCancelRecognition}
          shortcut={shortcut} floorShortcut={floorShortcut} />}
  </div>;
}

