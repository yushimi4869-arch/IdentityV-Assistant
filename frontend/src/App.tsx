import { messageLanguage } from "./messageLanguage";
import { DEFAULT_HOTKEYS, hotkeyCommand, overlayHotkeyConflict } from "./hotkeys";
import { memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { isTauri } from "@tauri-apps/api/core";
import { version as appVersion } from "../package.json";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { bridge } from "./bridge";
import JournalPage from "./JournalPage";
import OverlayView, { isOverlayWindow } from "./OverlayView";
import GameLauncher from "./GameLauncher";
import UpdatePanel from "./UpdatePanel";
import SupportPanel from "./SupportPanel";
import { useDialog } from "./useDialog";
import { useJournalRecognition } from "./useJournalRecognition";
import { NumberInput, KeywordsInput } from "./SettingsInput";
import SettingRow, { SettingGroup } from "./SettingRow";
import Icon, { type IconName } from "./Icon";
import { defaultJournalRunSettings, defaultJournalSettings, type JournalRunSettings, type JournalSettings } from "./journalData";
import { appendLogBatch, appendNormalLogBatch, filterLogs, isWindowDiagnostic, logDetails, progressLog, type LogEntry, type LogLevel } from "./logs";
import type {
  CaptureFrame,
  EngineEvent,
  EngineSnapshot,
  JournalRunConfig,
  JournalTaskProgress,
  OverlayRuntimeState,
  Settings,
  TaskItem,
  TemplateTestResult,
  WindowInfo,
} from "./types";

const appIcon = new URL("../../src-tauri/icons/128x128@2x.png", import.meta.url).href;
const feedbackGroup = "1131511789";
const feedbackGroupUrl = "https://qun.qq.com/universal-share/share?ac=1&authKey=A5oqnLSwmKWjwpkhqBu2xhRE0uCQmSJnmCdoVujD0gy3KTqn1shZ94%2BXPahd85g7&busi_data=eyJncm91cENvZGUiOiIxMTMxNTExNzg5IiwidG9rZW4iOiJaQk5oVmR2dGIxOXJxVnVUR0NSRnM4YzdVL3JwN1NUNkhNWVZVUmRYUUg2Q3Z3dGd5VmRvVEppMzZ6VlMvaTI3IiwidWluIjoiMjczMzc0MTU4MSJ9&data=GawayX1cxudBlw4ewysTk07hQVFVWc7eAh1mw13f_U6l9ZT2c3V6NJa4uotAZMnglCMuwXerPYrKVkRZDuJAfg&svctype=4&tempid=h5_group_info";

type Page =
  | "dashboard"
  | "tasks"
  | "launcher"
  | "journal"
  | "runtime"
  | "debug"
  | "logs"
  | "settings";
type Language = Settings["app"]["language"];
interface TaskProgress {
  taskId: string;
  stage: string;
  role: "hunter" | "survivor" | "bad_child" | null;
  completedCycles: number;
  result?: string;
  taskElapsed?: number;
  stageElapsed?: number;
  pauseReason?: string | null;
  nextAction?: string;
}
interface TaskControlEvent {
  revision: number;
  type: "task_started" | "task_paused" | "task_resumed" | "task_finished" | "task_preflight";
  taskId?: string;
}

const translations = {
  "zh-CN": {
    nav: {
      dashboard: "概览",
      tasks: "任务",
      launcher: "游戏启动",
      journal: "加页手记",
      runtime: "服务详情",
      debug: "捕捉诊断",
      logs: "运行日志",
      settings: "设置",
      about: "关于",
    },
    localConsole: "本地运行",
    localOnly: "数据仅保存在此设备",
    engine: "自动化服务",
    windowControls: {
      minimize: "最小化",
      maximize: "最大化或还原",
      close: "关闭",
    },
    closeNotice: "关闭提示",
    ready: "应用已就绪，等待自动化服务连接。",
    states: {
      stopped: "已停止",
      starting: "启动中",
      idle: "就绪",
      running: "运行中",
      paused: "已暂停",
      stopping: "停止中",
      error: "异常",
    },
    taskStates: {
      idle: "空闲",
      queued: "等待中",
      running: "执行中",
      paused: "已暂停",
    },
    levels: { debug: "调试", info: "信息", warning: "警告", error: "错误" },
    taskNames: {
      login_lobby: [
        "登录进大厅",
        "自动识别当前登录画面，选择平台并关闭弹窗，直到进入归宿",
      ],
      blackjack: ["黑杰克", "自动匹配、游玩并返回归宿"],
      hunter_match: ["自动监管者匹配", "自动进入普通匹配、游玩并返回归宿"],
      hunter_rank: ["自动监管者排位", "自动进入传统排位、游玩并返回归宿"],
      hide_seek: ["捉迷藏", "自动匹配坏孩子、完成对局并返回归宿"],
      journal: ["加页手记自动通关", "自动进入加页手记对局、搜刮物资并撤离"],
    },
    dashboard: {
      eyebrow: "自动化服务状态",
      noTask: "自动化服务尚未执行任务。",
      taskState: "任务状态：",
      start: "启动服务",
      stop: "停止",
      restart: "重启",
      process: "服务进程",
      notStarted: "未启动",
      heartbeat: "连接延迟",
      enabledTasks: "启用任务",
      version: "服务版本",
      overview: "任务概况",
      overviewHint: "当前配置中的自动任务",
      manage: "管理任务",
      logs: "运行日志",
      logsHint: "最近的运行记录",
      viewLogs: "查看全部",
      noLogs: "暂无日志。",
    },
    tasks: {
      title: "自动任务",
      hint: "按列表顺序依次执行已启用任务。",
      startEnabled: "启动已启用任务",
      pause: "暂停",
      resume: "恢复",
      execute: "执行",
      startTask: "启动任务",
      pauseTask: "暂停任务",
      resumeTask: "恢复任务",
      stopTask: "停止任务",
      edit: "编辑",
      closeEdit: "收起",
      infiniteLoop: "无限循环",
      cameraScale: "视角转动幅度（%）",
      editHint: "更改会自动保存，并立即应用到正在运行的服务。",
      overlayToggle: "实时日志依附",
      overlayToggleHint: "显示或隐藏依附在游戏窗口上的实时日志；任务未运行时也可手动预览",
    },
    progress: {
      title: "任务进度",
      cycles: "完成循环",
      role: "角色",
      hunter: "监管者",
      survivor: "求生者",
      bad_child: "坏孩子",
      unknown: "待确认",
      results: { completed: "已完成", user_stopped: "已停止", timeout: "等待超时", window_lost: "窗口已关闭", window_recovery_timeout: "窗口恢复超时", engine_error: "执行失败" },
      stages: {
        platform_choice: "选择登录平台", login_landing: "等待登录", announcement: "处理公告", activity_popup: "处理活动弹窗", home_lobby: "已到大厅",
        starting: "正在启动", waiting_home: "等待归宿", home: "已到归宿",
        waiting_chaos: "等待混沌纷争", chaos: "混沌纷争",
        waiting_blackjack: "等待黑杰克", blackjack: "黑杰克",
        waiting_start_case: "等待开始案件还原", start_case: "准备匹配",
        waiting_matching: "等待匹配", matching: "匹配中",
        waiting_ready_case: "等待确认匹配", ready_case: "确认匹配",
        waiting_ready_start: "等待准备开始", ready_start: "准备开始",
        waiting_card_confirm: "等待卡牌", card_confirm: "收下卡牌",
        waiting_role: "等待对局角色", playing: "对局中",
        continue: "进入结算画面", waiting_return_lobby: "等待返回大厅",
        return_lobby: "返回大厅", cycle_complete: "本局完成",
        diary: "日记推理", rank_entry: "排位模式", traditional_rank: "传统排位",
        hunter_choice: "选择监管者", normal_matching: "普通匹配中", rank_matching: "排位匹配中",
        queue_warning: "阵营队列人数过多", result_first: "进入结算画面",
        result_second: "进入第二个结算画面", surrendering: "等待投降", surrender: "投降菜单",
        loading: "加载中", running: "运行中",
        waiting_hide_seek: "等待捉迷藏", hide_seek: "捉迷藏",
        waiting_bad_child: "等待坏孩子", bad_child: "选择坏孩子",
        waiting_start_game: "等待开始游戏", start_game: "准备匹配",
        hide_seek_matching: "捉迷藏匹配中", waiting_f: "等待进入对局",
        disguise: "寻找伪装", waiting_r_blocked: "确认伪装状态",
        moving_to_fix: "寻找固定位置", waiting_v_fixed: "等待固定完成",
        fixed: "成功固定", eliminated: "已淘汰", hide_seek_results: "进入结算画面",
        f_initial: "寻找伪装", r_blocked: "已伪装", v_ready: "寻找固定位置",
        v_fixed: "成功固定", living_no_v: "固定消失", death_f: "已淘汰",
        prepare: "准备", waiting_lobby: "等待进入大厅", entering: "进入对门",
        evacuating: "撤离", submitting: "提交", settling: "结算",
      },
    },
    runtime: {
      snapshot: "服务状态数据",
      refreshHint: "每 5 秒自动刷新",
      refresh: "立即刷新",
      latestEvent: "最新任务事件",
      command: "调度命令",
      commandHint: "直接向本地自动化服务发送 JSON 指令",
      send: "发送命令",
      invalidJson: "请输入有效的 JSON 对象。",
      sendCommand: "发送运行时命令",
    },
    debug: {
      gameWindow: "游戏窗口",
      gameWindowHint: "检查当前桌面上的目标窗口。",
      detect: "检测窗口",
      found: "已找到",
      notFound: "未找到",
      status: "状态",
      title: "标题",
      process: "进程 / PID",
      className: "窗口类名",
      clientRect: "客户区",
      dpi: "DPI 缩放",
      windowState: "窗口状态",
      responding: "响应状态",
      responsive: "正常响应",
      unresponsive: "未响应",
      foreground: "前台",
      background: "后台",
      minimized: "已最小化",
      restored: "未最小化",
      matchReasons: "匹配依据",
      captureBackend: "捕获后端",
      configuredBackend: "配置后端",
      captureNote: "捕捉备注",
      requestId: "请求编号",
      resolution: "画面尺寸",
      filePath: "文件位置",
      errorTitle: "操作未完成",
      matchReasonLabels: { process: "进程名", title: "窗口标题", class: "窗口类名" },
      preview: "画面预览",
      previewHint: "获取最近一帧，文件保存在自动化服务的 debug 文件夹。",
      capture: "捕获画面",
      captureAlt: "最近捕获的游戏画面",
      noFrame: "尚未捕获画面",
      capturedAt: "捕获时间",
      duration: "耗时",
      fileSize: "文件大小",
      captureRegion: "捕获区域",
      windowHandle: "窗口句柄",
      template: "模板识别",
      templateHint:
        "填写 assets/templates 下的相对文件路径，结果会通过服务消息显示。",
      templatePath: "模板路径",
      templatePlaceholder: "例如：lobby/start.png",
      testTemplate: "测试模板",
      result: "结果",
      matched: "已匹配",
      unmatched: "未匹配",
      confidence: "置信度",
      input: "输入测试",
      inputHint: "输入测试默认关闭。首次操作会先启用开发者输入模式；当前：",
      enabled: "已启用",
      disabled: "未启用",
      testClick: "测试点击",
      testEsc: "测试 Esc",
      lastAction: "最近计划操作",
      detectWindow: "检测窗口",
      captureFrame: "捕获画面",
      testTemplateRequest: "测试模板",
      clickTest: "点击测试",
      keyTest: "按键测试",
    },
    logs: {
      all: "全部级别",
      filter: "筛选日志",
      clear: "清空当前会话日志",
      time: "时间",
      level: "级别",
      source: "来源",
      message: "消息",
      empty: "没有匹配的日志。",
      previous: "上一页",
      next: "下一页",
      jump: "跳转",
      page: "页",
      total: "条记录",
    },
    settings: {
      general: "常规",
      generalHint: "切换语言后，界面文本会立即更新。",
      theme: "界面主题",
      system: "跟随系统",
      light: "浅色",
      dark: "深色",
      language: "界面语言",
      launch: "启动应用时启动自动化服务",
      preventSystemSleep: "禁止电脑自动休眠",
      preventDisplaySleep: "禁止自动熄屏和闲置锁屏",
      gameWindow: "游戏窗口",
      gameWindowHint: "通过进程名、标题关键词和窗口类名定位游戏窗口。",
      windowResolution: "游戏分辨率",
      windowPosition: "窗口位置",
      borderlessLayout: "无边框布局",
      borderlessLayoutHint: "默认保留游戏原窗口样式，仅调整客户区尺寸与位置；开启后任务运行期间剥边框并置顶。",
      alwaysOnTop: "游戏窗口置顶",
      alwaysOnTopHint: "任务运行期间把游戏窗口保持在其他窗口之上；关闭后不再强制置顶，仍会调整客户区尺寸与位置。",
      focusGameOnStart: "启动任务前聚焦游戏窗口",
      focusGameOnStartHint: "开始任务前由助手把游戏窗口切到前台，避免引擎因 Windows 前台锁无法发送输入；关闭后不主动切换焦点。",
      refocusGameWhenRunning: "运行中失焦自动拉回",
      refocusGameWhenRunningHint: "任务运行期间，游戏窗口失焦超过 1 秒会自动切回前台；若检测到您在连续切换窗口，会暂停自动拉回 60 秒，避免和您抢鼠标。关闭后不再干预前台窗口。",
      overlayAlwaysOnTop: "日志遮罩始终置顶",
      overlayAlwaysOnTopHint: "任务运行期间让实时日志遮罩保持在其他窗口之上，并每秒重申一次，避免被游戏或其他置顶窗口压住；只作用于日志遮罩，不改变游戏窗口的层级。",
      windowPositions: { center: "居中", unrestricted: "无限制", top_left: "左上", top_right: "右上", bottom_left: "左下", bottom_right: "右下" },
      titleKeywords: "窗口标题关键词",
      processNames: "进程名",
      classNames: "窗口类名",
      loginAutomation: "登录自动化",
      loginAutomationHint: "随机偏移始终启用；每次点击前会重复确认当前画面。",
      loginPlatform: "登录平台",
      android: "Android",
      ios: "iOS",
      loginTimeout: "最长等待时间（秒）",
      screenshotDelay: "点击后等待截图（毫秒）",
      clickDelay: "识别后等待点击（毫秒）",
      positionJitter: "点击位置随机范围（像素）",
      intervalJitter: "点击间隔随机范围（毫秒）",
      durationJitter: "按住时长随机范围（毫秒）",
      developerMode: "开发者模式",
      developerModeHint: "显示完整日志、服务详情与手动命令",
      developerSection: "开发者设置",
      developerSectionHint: "以下选项用于诊断和高级调整。",
      engineCapture: "服务与捕捉",
      engineCaptureHint: "服务与捕捉诊断设置。",
      heartbeat: "连接检测间隔（秒）",
      captureBackend: "捕获后端",
      auto: "自动选择",
      windowCapture: "窗口捕捉（推荐）",
      idleFps: "空闲帧率",
      memoryProtection: "内存占用保护",
      memoryProtectionHint: "系统内存超过 90% 时清理未使用缓存",
      recognition: "识别与诊断",
      threshold: "模板匹配阈值",
      journalRun: "加页手记自动任务",
      journalRunHint: "设置单局预算、连续轮数与实时画面快照；难度固定为新手 S0。",
      journalSec: "单局预算（秒）",
      journalLoop: "连续完成轮数",
      journalLiveSnap: "保存实时画面快照",
      journalSecHint: "按有效运行时间计算，暂停不计入；每局结束时停止。",
      journalLoopHint: "完成指定轮数后自动结束，最多 10 轮。",
      journalLiveSnapHint: "每 10 秒保存最新一帧到 journal\\live_snaps，最多 120 张。",
      overlayTitle: "实时日志依附",
      overlayHint: "把游戏实时运行日志贴在游戏窗口旁；默认侧边栏，也可切换为左下角遮罩。",
      overlayModeLabel: "依附模式",
      overlayOff: "关闭",
      overlaySidebar: "侧边栏",
      overlayCorner: "左下角遮罩",
      overlayModeHint: "侧边栏位于游戏窗口右侧外，不影响识别；左下角遮罩覆盖部分游戏画面，任务运行时会强制优先使用 WGC 窗口捕捉。",
      overlayInteractive: "允许鼠标操作日志遮罩",
      overlayInteractiveHint: "默认点击穿透且不抢焦点，不会挡住游戏输入；开启后可以滚动日志，但落在遮罩上的点击不会再传给游戏（左下角遮罩会挡住该区域的游戏点击）。",
      overlayStateLabel: "当前状态",
      overlayStateVisible: "侧边栏已显示",
      overlayStateVisibleManual: "侧边栏已显示（手动预览）",
      overlayStateHiddenTaskInactive: "已隐藏：任务未运行",
      overlayStateHiddenManualOff: "已隐藏：手动关闭",
      overlayStateHiddenModeOff: "已隐藏：模式 off",
      overlayStateHiddenUnavailable: "已隐藏：游戏窗口不可用",
      overlayStateUnknown: "状态未知",
      overlayManualPreviewHint: "任务未运行时也可手动预览",
      globalHotkeys: "全局快捷键",
      globalHotkeysHint: "全局生效（含游戏前台）。启动键在任务空闲时启动任务页选中的任务（默认加页手记），暂停时恢复；停止键停止当前任务；遮罩开关键在任务运行中或手动预览时显示/隐藏实时日志。若组合键已被占用，注册会失败并提示，旧快捷键保持有效。",
      hotkeyStartLabel: "启动任务",
      hotkeyStopLabel: "停止任务",
      hotkeyOverlayLabel: "切换实时日志遮罩",
      hotkeyStartHint: "例如 Ctrl+Alt+J",
      hotkeyStopHint: "例如 Ctrl+Alt+K",
      hotkeyOverlayHint: "例如 Ctrl+Alt+O；任务未运行时也可显示或隐藏预览",
      hotkeyConflictWarning: "与启动或停止快捷键重复：仍可保存，但该组合可能无法注册。",
      hotkeyAction: { start: "快捷键启动任务", stop: "快捷键停止任务" },
      autosave: "更改会自动保存",
    },
    about: {
      name: "第五人格助手",
      description:
        "面向第五人格玩家的本地自动化助手，用于连接游戏窗口并执行任务。",
      version: "版本",
      author: "作者",
      license: "许可证",
      stack: "技术栈",
    },
    actionSent: (label: string) => `${label}请求已发送。`,
    actionNotice: (label: string) => `${label}请求已发送`,
    actionFailed: (label: string, error: string) => `${label}失败：${error}`,
    waitingEvent: (label: string) => `${label}请求已发送，等待服务返回结果。`,
    readFrameFailed: (error: string) => `无法读取调试画面：${error}`,
    snapshotFailed: (error: string) => `无法读取运行时快照：${error}`,
    taskEvent: (state: string) => `任务状态：${state}`,
    transitionEvent: (from: string, to: string) => `状态迁移：${from} → ${to}`,
    finishedEvent: (reason: string) => `任务结束：${reason}`,
    receivedEvent: "收到服务消息",
  },
  "en-US": {
    nav: {
      dashboard: "Overview",
      tasks: "Tasks",
      launcher: "Game launch",
      journal: "Journal",
      runtime: "Service details",
      debug: "Capture diagnostics",
      logs: "Service logs",
      settings: "Settings",
      about: "About",
    },
    localConsole: "Local service",
    localOnly: "Data stays on this device",
    engine: "Automation service",
    windowControls: {
      minimize: "Minimize",
      maximize: "Maximize or restore",
      close: "Close",
    },
    closeNotice: "Dismiss notification",
    ready: "The app is ready and waiting for the automation service.",
    states: {
      stopped: "Stopped",
      starting: "Starting",
      idle: "Ready",
      running: "Running",
      paused: "Paused",
      stopping: "Stopping",
      error: "Error",
    },
    taskStates: {
      idle: "Idle",
      queued: "Queued",
      running: "Running",
      paused: "Paused",
    },
    levels: {
      debug: "Debug",
      info: "Info",
      warning: "Warning",
      error: "Error",
    },
    taskNames: {
      login_lobby: [
        "Enter the home lobby",
        "Detects the current login screen, selects a platform, and dismisses popups until home is reached",
      ],
      blackjack: ["Blackjack", "Match, play and return to the home lobby"],
      hunter_match: ["Automatic Hunter Match", "Join a normal hunter match, play and return home"],
      hunter_rank: ["Automatic Hunter Rank", "Join traditional hunter rank, play and return home"],
      hide_seek: ["Hide and Seek", "Match as a Bad Child, finish the round, and return home"],
      journal: ["Journal auto run", "Enter a Journal match automatically, loot, and evacuate"],
    },
    dashboard: {
      eyebrow: "AUTOMATION SERVICE",
      noTask: "The automation service is not running a task.",
      taskState: "Task status: ",
      start: "Start service",
      stop: "Stop",
      restart: "Restart",
      process: "Service process",
      notStarted: "Not started",
      heartbeat: "Connection delay",
      enabledTasks: "Enabled tasks",
      version: "Service version",
      overview: "Task overview",
      overviewHint: "Automated tasks in the current configuration",
      manage: "Manage tasks",
      logs: "Logs",
      logsHint: "Most recent activity",
      viewLogs: "View all",
      noLogs: "No log entries yet.",
    },
    tasks: {
      title: "Automated tasks",
      hint: "The automation service runs enabled tasks one at a time.",
      startEnabled: "Start enabled tasks",
      pause: "Pause",
      resume: "Resume",
      execute: "Run",
      startTask: "Start task",
      pauseTask: "Pause task",
      resumeTask: "Resume task",
      stopTask: "Stop task",
      edit: "Edit",
      closeEdit: "Collapse",
      infiniteLoop: "Loop indefinitely",
      cameraScale: "Camera turn scale (%)",
      editHint: "Changes are saved automatically and applied to the running service.",
      overlayToggle: "Live log overlay",
      overlayToggleHint: "Show or hide the live run log attached to the game window; manual preview works even while no task is running",
    },
    progress: {
      title: "Task progress",
      cycles: "Completed cycles",
      role: "Role",
      hunter: "Hunter",
      survivor: "Survivor",
      bad_child: "Bad Child",
      unknown: "Unconfirmed",
      results: { completed: "Completed", user_stopped: "Stopped", timeout: "Timed out", window_lost: "Game window lost", window_recovery_timeout: "Window recovery timed out", engine_error: "Failed" },
      stages: {
        platform_choice: "Choosing login platform", login_landing: "Waiting for login", announcement: "Handling announcement", activity_popup: "Handling activity popup", home_lobby: "At lobby",
        starting: "Starting", waiting_home: "Waiting for home", home: "At home",
        waiting_chaos: "Waiting for Chaos", chaos: "Chaos mode",
        waiting_blackjack: "Waiting for Blackjack", blackjack: "Blackjack",
        waiting_start_case: "Waiting to start case", start_case: "Preparing match",
        waiting_matching: "Waiting for match", matching: "Matching",
        waiting_ready_case: "Waiting for match confirmation", ready_case: "Confirming match",
        waiting_ready_start: "Waiting for ready", ready_start: "Ready to start",
        waiting_card_confirm: "Waiting for card", card_confirm: "Taking card",
        waiting_role: "Waiting for role", playing: "Playing",
        continue: "Match ended", waiting_return_lobby: "Waiting to return",
        return_lobby: "Returning to lobby", cycle_complete: "Cycle complete",
        diary: "Diary deduction", rank_entry: "Rank mode", traditional_rank: "Traditional rank",
        hunter_choice: "Choose hunter", normal_matching: "Normal matching", rank_matching: "Rank matching",
        queue_warning: "Hunter queue is full", result_first: "First result page",
        result_second: "Second result page", surrendering: "Waiting to surrender", surrender: "Surrender menu",
        loading: "Loading", running: "Running",
        waiting_hide_seek: "Waiting for Hide and Seek", hide_seek: "Hide and Seek",
        waiting_bad_child: "Waiting for Bad Child", bad_child: "Choosing Bad Child",
        waiting_start_game: "Waiting to start game", start_game: "Starting game",
        hide_seek_matching: "Hide and Seek matching", waiting_f: "Waiting for the round",
        disguise: "Finding a disguise", waiting_r_blocked: "Confirming disguise state",
        moving_to_fix: "Moving before fixing", waiting_v_fixed: "Waiting for fixed state",
        fixed: "Fixed in place", eliminated: "Eliminated", hide_seek_results: "Round results",
        f_initial: "Finding a disguise", r_blocked: "Disguised", v_ready: "Moving before fixing",
        v_fixed: "Fixed in place", living_no_v: "Fixing lost, using skills", death_f: "Eliminated",
        prepare: "Preparing", waiting_lobby: "Waiting for lobby", entering: "Entering",
        evacuating: "Evacuating", submitting: "Submitting", settling: "Settling",
      },
    },
    runtime: {
      snapshot: "Service status data",
      refreshHint: "Refreshes every 5 seconds",
      refresh: "Refresh now",
      latestEvent: "Latest task event",
      command: "Scheduler command",
      commandHint: "Send a JSON instruction directly to the local automation service",
      send: "Send command",
      invalidJson: "Enter a valid JSON object.",
      sendCommand: "Send runtime command",
    },
    debug: {
      gameWindow: "Game window",
      gameWindowHint: "Inspect the target window on the current desktop.",
      detect: "Detect window",
      found: "Found",
      notFound: "Not found",
      status: "Status",
      title: "Title",
      process: "Process / PID",
      className: "Window class",
      clientRect: "Client area",
      dpi: "DPI scale",
      windowState: "Window state",
      responding: "Response status",
      responsive: "Responsive",
      unresponsive: "Not responding",
      foreground: "Foreground",
      background: "Background",
      minimized: "Minimized",
      restored: "Not minimized",
      matchReasons: "Match reasons",
      captureBackend: "Capture backend",
      configuredBackend: "Configured backend",
      captureNote: "Capture note",
      requestId: "Request ID",
      resolution: "Frame size",
      filePath: "File location",
      errorTitle: "Operation did not complete",
      matchReasonLabels: { process: "Process name", title: "Window title", class: "Window class" },
      preview: "Frame preview",
      previewHint:
        "Get the latest frame. Files are saved to the automation service's debug folder.",
      capture: "Capture frame",
      captureAlt: "Most recently captured game frame",
      noFrame: "No frame captured",
      capturedAt: "Captured at",
      duration: "Duration",
      fileSize: "File size",
      captureRegion: "Capture region",
      windowHandle: "Window handle",
      template: "Template matching",
      templateHint:
        "Enter a relative path under assets/templates. The result arrives through a service message.",
      templatePath: "Template path",
      templatePlaceholder: "For example: lobby/start.png",
      testTemplate: "Test template",
      result: "Result",
      matched: "Matched",
      unmatched: "Not matched",
      confidence: "Confidence",
      input: "Input test",
      inputHint:
        "Input tests start disabled. The first action enables developer input mode; current state: ",
      enabled: "Enabled",
      disabled: "Disabled",
      testClick: "Test click",
      testEsc: "Test Esc",
      lastAction: "Latest planned action",
      detectWindow: "Detect window",
      captureFrame: "Capture frame",
      testTemplateRequest: "Test template",
      clickTest: "Click test",
      keyTest: "Key test",
    },
    logs: {
      all: "All levels",
      filter: "Filter logs",
      clear: "Clear session logs",
      time: "Time",
      level: "Level",
      source: "Source",
      message: "Message",
      empty: "No matching logs.",
      previous: "Previous",
      next: "Next",
      jump: "Go",
      page: "Page",
      total: "entries",
    },
    settings: {
      general: "General",
      generalHint: "Changing the language updates the interface immediately.",
      theme: "Interface theme",
      system: "Use system setting",
      light: "Light",
      dark: "Dark",
      language: "Interface language",
      launch: "Start the automation service when the app opens",
      preventSystemSleep: "Prevent computer sleep",
      preventDisplaySleep: "Prevent display sleep and idle lock",
      gameWindow: "Game window",
      gameWindowHint:
        "Find the game window by process name, title keywords, and window class.",
      windowResolution: "Game resolution",
      windowPosition: "Window position",
      borderlessLayout: "Borderless layout",
      borderlessLayoutHint:
        "Keep the game's original window style by default and only adjust the client size and position. When enabled, the frame is removed and the window stays on top while a task runs.",
      alwaysOnTop: "Keep game window on top",
      alwaysOnTopHint:
        "Keep the game window above other windows while a task runs. When off, the window is no longer forced on top; its client size and position are still adjusted.",
      focusGameOnStart: "Focus the game before starting a task",
      focusGameOnStartHint:
        "Bring the game window forward before a task starts so Windows' foreground lock cannot block engine input. When off, focus is left untouched.",
      refocusGameWhenRunning: "Pull the game back when focus is lost",
      refocusGameWhenRunningHint:
        "While a task runs, pull the game back to the foreground after it has been unfocused for one second. If you switch windows twice within ten seconds, auto-refocus pauses for 60 seconds so it does not fight your mouse. When off, foreground focus is never touched.",
      overlayAlwaysOnTop: "Keep the log overlay on top",
      overlayAlwaysOnTopHint:
        "Keep the live log overlay above other windows while a task runs and re-assert it once a second so the game or another topmost window cannot bury it. This only affects the log overlay, never the game window's z-order.",
      windowPositions: { center: "Center", unrestricted: "Unrestricted", top_left: "Top left", top_right: "Top right", bottom_left: "Bottom left", bottom_right: "Bottom right" },
      titleKeywords: "Window title keywords",
      processNames: "Process names",
      classNames: "Window classes",
      loginAutomation: "Login automation",
      loginAutomationHint:
        "Random variation is always enabled. The current screen is confirmed again before every click.",
      loginPlatform: "Login platform",
      android: "Android",
      ios: "iOS",
      loginTimeout: "Maximum wait time (seconds)",
      screenshotDelay: "Wait before screenshot after click (ms)",
      clickDelay: "Wait before click after detection (ms)",
      positionJitter: "Click position variation (px)",
      intervalJitter: "Click interval variation (ms)",
      durationJitter: "Click hold variation (ms)",
      developerMode: "Developer mode",
      developerModeHint: "Show full logs, service details and manual commands",
      developerSection: "Developer settings",
      developerSectionHint: "These options are intended for diagnostics and advanced tuning.",
      engineCapture: "Service and capture",
      engineCaptureHint: "Service and capture diagnostic settings.",
      heartbeat: "Connection check interval (seconds)",
      captureBackend: "Capture backend",
      auto: "Automatic",
      windowCapture: "Window capture (recommended)",
      idleFps: "Idle frame rate",
      memoryProtection: "Memory protection",
      memoryProtectionHint: "Release unused caches when system memory usage exceeds 90%",
      recognition: "Recognition and diagnostics",
      threshold: "Template match threshold",
      journalRun: "Journal auto run",
      journalRunHint: "Set the per-round budget, round count and live snapshots. Difficulty is fixed to Novice S0.",
      journalSec: "Per-round budget (seconds)",
      journalLoop: "Rounds to complete",
      journalLiveSnap: "Save live snapshots",
      journalSecHint: "Counts active runtime only; pauses are excluded. The round stops when the budget ends.",
      journalLoopHint: "The task ends after the requested rounds, up to 10.",
      journalLiveSnapHint: "Save the latest frame every 10 seconds to journal\\live_snaps, up to 120 files.",
      overlayTitle: "Live log overlay",
      overlayHint: "Attach live run logs to the game window. The sidebar is the default; a bottom-left corner mask is also available.",
      overlayModeLabel: "Overlay mode",
      overlayOff: "Off",
      overlaySidebar: "Sidebar",
      overlayCorner: "Bottom-left corner",
      overlayModeHint: "The sidebar sits outside the game window on the right and does not affect recognition. The corner mask covers part of the game view, so tasks prefer WGC window capture while it is enabled.",
      overlayInteractive: "Allow mouse interaction with the log overlay",
      overlayInteractiveHint: "By default the overlay is click-through and never activates, so game input passes through. When enabled the log can be scrolled, but clicks on the overlay no longer reach the game (the corner mask will block clicks in that area).",
      overlayStateLabel: "Current state",
      overlayStateVisible: "Sidebar is visible",
      overlayStateVisibleManual: "Sidebar is visible (manual preview)",
      overlayStateHiddenTaskInactive: "Hidden: no task is running",
      overlayStateHiddenManualOff: "Hidden: manually closed",
      overlayStateHiddenModeOff: "Hidden: mode off",
      overlayStateHiddenUnavailable: "Hidden: game window unavailable",
      overlayStateUnknown: "State unknown",
      overlayManualPreviewHint: "Manual preview works even while no task is running",
      globalHotkeys: "Global shortcuts",
      globalHotkeysHint: "Work globally, including while the game is in the foreground. Start launches the task selected on the Tasks page (journal by default) when idle and resumes when paused; Stop stops the current task; the overlay key shows or hides the live log, including manual preview while no task runs. If a combination is already taken, registration fails with a notice and the previous shortcuts stay active.",
      hotkeyStartLabel: "Start task",
      hotkeyStopLabel: "Stop task",
      hotkeyOverlayLabel: "Toggle live log overlay",
      hotkeyStartHint: "For example Ctrl+Alt+J",
      hotkeyStopHint: "For example Ctrl+Alt+K",
      hotkeyOverlayHint: "For example Ctrl+Alt+O; preview works even when no task is running",
      hotkeyConflictWarning: "Duplicates the start or stop shortcut: saving is allowed, but the combination may not register.",
      hotkeyAction: { start: "Shortcut start task", stop: "Shortcut stop task" },
      autosave: "Changes are saved automatically",
    },
    about: {
      name: "Identity V Assistant",
      description:
        "A local automation assistant for Identity V players that connects to the game window and runs tasks.",
      version: "Version",
      author: "Author",
      license: "License",
      stack: "Stack",
    },
    actionSent: (label: string) => `${label} request sent.`,
    actionNotice: (label: string) => `${label} request sent`,
    actionFailed: (label: string, error: string) => `${label} failed: ${error}`,
    waitingEvent: (label: string) =>
      `${label} request sent; waiting for the service response.`,
    readFrameFailed: (error: string) =>
      `Could not read the debug frame: ${error}`,
    snapshotFailed: (error: string) =>
      `Could not read the runtime snapshot: ${error}`,
    taskEvent: (state: string) => `Task state: ${state}`,
    transitionEvent: (from: string, to: string) =>
      `State transition: ${from} → ${to}`,
    finishedEvent: (reason: string) => `Task finished: ${reason}`,
    receivedEvent: "Service message received",
  },
} as const;

const nav: Array<{ id: Page; icon: IconName }> = [
  { id: "dashboard", icon: "dashboard" },
  { id: "tasks", icon: "tasks" },
  { id: "launcher", icon: "game" },
  { id: "journal", icon: "journal" },
  { id: "runtime", icon: "runtime" },
  { id: "debug", icon: "debug" },
  { id: "logs", icon: "logs" },
  { id: "settings", icon: "settings" },
];
const initialTasks: TaskItem[] = [
  {
    id: "login_lobby",
    name: "login_lobby",
    description: "",
    enabled: true,
    status: "idle",
  },
  {
    id: "journal",
    name: "journal",
    description: "",
    enabled: false,
    status: "idle",
  },
  {
    id: "blackjack",
    name: "blackjack",
    description: "",
    enabled: false,
    status: "idle",
  },
  {
    id: "hunter_match",
    name: "hunter_match",
    description: "",
    enabled: false,
    status: "idle",
  },
  {
    id: "hunter_rank",
    name: "hunter_rank",
    description: "",
    enabled: false,
    status: "idle",
  },
  {
    id: "hide_seek",
    name: "hide_seek",
    description: "",
    enabled: false,
    status: "idle",
  },
];
const defaults: Settings = {
  tasks: { enabled: ["login_lobby"] },
  journal: { ...defaultJournalRunSettings },
  journal_view: { ...defaultJournalSettings },
  app: {
    language: "zh-CN",
    theme: "light",
    launch_engine_on_start: false,
    launch_on_login: false,
    minimize_to_tray: false,
    ui_scale_percent: 100,
    engine_hotkey: "F3",
    recognition_hotkey: "P",
    floor_hotkey: "F6",
    diagnostic_images: false,
    update_prereleases: false,
    developer_mode: false,
    prevent_system_sleep: false,
    prevent_display_sleep: false,
    check_updates_on_start: true,
    update_source: "direct",
  },
  engine: {
    memory_protection: false,
    heartbeat_interval_seconds: 2,
  },
  game_window: {
    executable_path: "",
    resolution: "1600x900",
    position: "top_right",
    borderless_layout: false,
    always_on_top: true,
    focus_game_on_start: true,
    refocus_game_when_running: true,
    refocus_grace_sec: 1.0,
    refocus_cooldown_sec: 3.0,
    refocus_max_per_min: 10,
    refocus_respect_user_switch: true,
    process_names: ["dwrg.exe", "IdentityV.exe"],
    title_contains: ["第五人格", "Identity V"],
    class_names: [],
  },
  capture: { backend: "wgc", idle_fps: 3, active_fps: 10 },
  hotkeys: { ...DEFAULT_HOTKEYS },
  overlay: { mode: "sidebar", always_on_top: true, reassert_sec: 1.0, interactive: false },
  vision: { template_threshold: 0.85, state_confirmation_count: 2 },
  automation: {
    login_platform: "android",
    login_timeout_seconds: 300,
    screenshot_after_click_ms: 500,
    click_after_detection_ms: 500,
    click_position_jitter_px: 14,
    click_interval_jitter_ms: 120,
    click_duration_jitter_ms: 15,
    blackjack_infinite_loop: false,
    hunter_match_infinite_loop: false,
    hunter_rank_infinite_loop: false,
    hide_seek_infinite_loop: false,
    camera_turn_scale_percent: 100,
  },
  debug: { save_debug_screenshots: false, save_failure_screenshots: true, verbose_logs: false },
};
function now(language: Language) {
  return new Date().toLocaleTimeString(language, { hour12: false });
}
function asMessage(value: unknown) {
  return value instanceof Error ? value.message : String(value);
}
function engineState(snapshot: EngineSnapshot) {
  return snapshot.status ?? "stopped";
}
function stateLabel(state: string, language: Language) {
  return (
    translations[language].states[
      state as keyof (typeof translations)["zh-CN"]["states"]
    ] ?? state
  );
}
function statusLabel(status: TaskItem["status"], language: Language) {
  return translations[language].taskStates[status];
}
function taskCopy(task: TaskItem, language: Language) {
  return (
    translations[language].taskNames[
      task.id as keyof (typeof translations)["zh-CN"]["taskNames"]
    ] ?? [task.name, task.description]
  );
}
// The engine parses config.journal with JournalSettings.from_config; recognition
// preferences live in journal_view and never cross the process boundary.
function journalEngineConfig(journal?: JournalRunConfig): Record<string, unknown> {
  return {
    sec: journal?.sec ?? defaultJournalRunSettings.sec,
    loop: journal?.loop ?? defaultJournalRunSettings.loop,
    live_snap: journal?.live_snap ?? defaultJournalRunSettings.live_snap,
    stage: journal?.stage ?? defaultJournalRunSettings.stage,
    difficulty: "S0",
    foreground_wait_sec: journal?.foreground_wait_sec ?? defaultJournalRunSettings.foreground_wait_sec,
    foreground_wait_poll_sec: journal?.foreground_wait_poll_sec ?? defaultJournalRunSettings.foreground_wait_poll_sec,
  };
}
export function engineSettingsPayload(settings: Settings): Record<string, unknown> {
  const { journal: _journal, journal_view: _journalView, hotkeys: _hotkeys, ...rest } = settings;
  return { ...rest, journal: journalEngineConfig(settings.journal) };
}
const JOURNAL_STAGES = ["observe", "dry_run", "short", "limited", "normal"] as const;
function hydrateJournal(loaded: Settings): { run: JournalRunSettings; view: JournalSettings } {
  const legacy = (loaded.journal ?? {}) as unknown as Record<string, unknown>;
  // Old configs kept recognition preferences under journal; new configs use
  // journal for the engine and journal_view for recognition.
  const savedView = (loaded.journal_view ?? (legacy.season ? legacy : {})) as Partial<JournalSettings>;
  const view = { ...defaultJournalSettings, ...savedView };
  if (typeof legacy.view_difficulty === "string") view.difficulty = legacy.view_difficulty;
  const stage = JOURNAL_STAGES.includes(legacy.stage as (typeof JOURNAL_STAGES)[number])
    ? legacy.stage as JournalRunSettings["stage"]
    : defaultJournalRunSettings.stage;
  return {
    run: {
      sec: typeof legacy.sec === "number" ? legacy.sec : defaultJournalRunSettings.sec,
      loop: typeof legacy.loop === "number" ? legacy.loop : defaultJournalRunSettings.loop,
      live_snap: typeof legacy.live_snap === "boolean" ? legacy.live_snap : defaultJournalRunSettings.live_snap,
      stage,
      foreground_wait_sec: typeof legacy.foreground_wait_sec === "number"
        ? legacy.foreground_wait_sec : defaultJournalRunSettings.foreground_wait_sec,
      foreground_wait_poll_sec: typeof legacy.foreground_wait_poll_sec === "number"
        ? legacy.foreground_wait_poll_sec : defaultJournalRunSettings.foreground_wait_poll_sec,
    },
    view,
  };
}

function WindowTitleBar({ language }: { language: Language }) {
  const labels = translations[language].windowControls;
  const appWindow = getCurrentWindow();
  const runWindowAction = (action: () => Promise<unknown>) => {
    void action().catch(() => undefined);
  };
  return (
    <header className="window-titlebar">
      <div className="window-title" data-tauri-drag-region>
        <img className="window-title-mark" src={appIcon} alt="" draggable={false} data-tauri-drag-region />
        <span data-tauri-drag-region>Identity V Assistant</span>
        <span className="window-feedback-group" data-tauri-drag-region>{language === "zh-CN" ? "QQ 反馈群" : "QQ group"} · {feedbackGroup}</span>
      </div>
      <div className="window-drag-space" data-tauri-drag-region />
      <div className="window-controls">
        <button
          className="window-control"
          type="button"
          aria-label={labels.minimize}
          title={labels.minimize}
          onClick={() => runWindowAction(bridge.minimizeToTaskbar)}
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3 8.5h10" />
          </svg>
        </button>
        <button
          className="window-control"
          type="button"
          aria-label={labels.maximize}
          title={labels.maximize}
          onClick={() => runWindowAction(() => appWindow.toggleMaximize())}
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <rect x="3.5" y="3.5" width="9" height="9" rx="1" />
          </svg>
        </button>
        <button
          className="window-control window-close"
          type="button"
          aria-label={labels.close}
          title={labels.close}
          onClick={() => runWindowAction(() => appWindow.close())}
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="m4 4 8 8m0-8-8 8" />
          </svg>
        </button>
      </div>
    </header>
  );
}

export default function App() {
  if (isOverlayWindow()) return <OverlayView />;
  const [page, setPage] = useState<Page>("dashboard");
  const [pagePhase, setPagePhase] = useState<"enter" | "leave" | "idle">(() =>
    window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "idle" : "enter");
  const [pageDirection, setPageDirection] = useState(1);
  const pendingPageRef = useRef<Page>("dashboard");
  const pageTransitionTimer = useRef<number | null>(null);
  const workspaceRef = useRef<HTMLElement | null>(null);
  const [snapshot, setSnapshot] = useState<EngineSnapshot>({
    state: "stopped",
    queue_size: 0,
  });
  const engineStatusRef = useRef("stopped");
  const savedEngineSettingsRef = useRef("");
  const persistedSettingsRef = useRef("");
  const settingsSaveQueueRef = useRef<Promise<void>>(Promise.resolve());
  const [savedToast, setSavedToast] = useState<{ id: number; leaving: boolean } | null>(null);
  const [savedHovered, setSavedHovered] = useState(false);
  const [savedFocused, setSavedFocused] = useState(false);
  const savedToastRef = useRef<HTMLDivElement>(null);
  engineStatusRef.current = engineState(snapshot);
  const [tasks, setTasks] = useState(initialTasks);
  const enabledTaskIds = tasks.filter((task) => task.enabled).map((task) => task.id).join(",");
  const requestedTaskQueueRef = useRef<string[]>([]);
  const activeTaskIdRef = useRef<string | null>(null);
  // Last task chosen on the Tasks page; global start falls back to journal.
  const selectedTaskRef = useRef<string>("journal");
  const progressStagesRef = useRef(new Map<string, string>());
  const [taskControlEvent, setTaskControlEvent] = useState<TaskControlEvent>({
    revision: 0,
    type: "task_finished",
  });
  const [progress, setProgress] = useState<TaskProgress | null>(null);
  const [journalProgress, setJournalProgress] = useState<JournalTaskProgress | null>(null);
  const [preflight, setPreflight] = useState<EngineEvent | null>(null);
  const originalStart = useRef<{label: string; command: Record<string, unknown>} | null>(null);
  const [preflightBusy, setPreflightBusy] = useState(false);
  const [lifecyclePending, setLifecyclePending] = useState<"start" | "stop" | "restart" | null>(null);
  const lifecycleRequest = useRef<typeof lifecyclePending>(null);
  const lifecyclePromise = useRef<Promise<void>>(Promise.resolve());
  const [taskStartPending, setTaskStartPending] = useState(false);
  const taskStartRequest = useRef(false);
  const [restartPrompt, setRestartPrompt] = useState(false);
  const {dialog: restartDialog, closing: restartClosing, close: closeRestart} = useDialog(restartPrompt, () => setRestartPrompt(false));
  const {dialog: preflightDialog, closing: preflightClosing, close: closePreflight} = useDialog(Boolean(preflight), () => { setPreflight(null); originalStart.current = null; });
  const [settings, setSettings] = useState<Settings>(defaults);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [settingsLoadError, setSettingsLoadError] = useState("");
  const [settingsLoadAttempt, setSettingsLoadAttempt] = useState(0);
  const [settingsSaveError, setSettingsSaveError] = useState<{message: string; saved: boolean} | null>(null);
  const [eventError, setEventError] = useState("");
  const [snapshotError, setSnapshotError] = useState("");
  const [connectionAttempt, setConnectionAttempt] = useState(0);
  const supportBusyRef = useRef(false);
  const [supportBusy, setSupportBusy] = useState(false);
  const [supportRevision, setSupportRevision] = useState(0);
  const startupHandled = useRef(false);
  const language = settings.app.language;
  const languageRef = useRef<Language>(language);
  languageRef.current = language;
  const t = translations[language];
  const [logs, setLogs] = useState<LogEntry[]>(() => [
    {
      id: 1,
      at: now(defaults.app.language),
      level: "info",
      message: translations[defaults.app.language].ready,
      source: "ui",
      important: true,
    },
  ]);
  const [normalLogs, setNormalLogs] = useState(() => filterLogs(logs, "all", "", false));
  const pendingLogsRef = useRef<LogEntry[]>([]);
  const logFlushTimer = useRef<number | null>(null);
  const nextLogId = useRef(2);
  const [notice, setCurrentNotice] = useState<{ message: string; error: boolean; details?: string } | null>(null);
  const [visibleNotice, setVisibleNotice] = useState<typeof notice>(null);
  const dismissedNotice = useRef<typeof notice>(null);
  const [noticeHovered, setNoticeHovered] = useState(false);
  const [noticeFocused, setNoticeFocused] = useState(false);
  const noticeHeld = noticeHovered || noticeFocused;
  useEffect(() => {
    if (notice) { setVisibleNotice(notice); return; }
    if (noticeHeld) return;
    const timer = window.setTimeout(() => setVisibleNotice(null),
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 500);
    return () => window.clearTimeout(timer);
  }, [notice, noticeHeld]);
  useEffect(() => {
    if (!notice || noticeHeld) return;
    const timer = window.setTimeout(() => setCurrentNotice(null), 2000);
    return () => window.clearTimeout(timer);
  }, [notice, noticeHeld]);
  const [windowInfo, setWindowInfo] = useState<WindowInfo | null>(null);
  const [frame, setFrame] = useState<CaptureFrame | null>(null);
  const [diagnosticError, setDiagnosticError] = useState<EngineEvent | null>(
    null,
  );
  const frameLoadSequence = useRef(0);
  const [templateMatch, setTemplateMatch] = useState<TemplateTestResult | null>(
    null,
  );
  const [lastPlannedAction, setLastPlannedAction] =
    useState<EngineEvent | null>(null);
  const [developerInputEnabled, setDeveloperInputEnabled] = useState(false);
  const [runtimeEvent, setRuntimeEvent] = useState<EngineEvent | null>(null);
  const [overlayState, setOverlayState] = useState<OverlayRuntimeState | null>(null);
  const appendLog = useCallback(
    (level: LogLevel, message: string, source = "engine", important = false, persist = true, detailedOnly = false, details?: Record<string, unknown>) => {
      if (persist)
        void bridge.appendUiLog({ type: "ui_log", timestamp: new Date().toISOString(), level, source, message, important, detailedOnly, details }).catch(console.error);
      pendingLogsRef.current.push({
        id: nextLogId.current++,
        at: now(languageRef.current),
        level,
        message,
        source,
        important,
        detailedOnly,
        details,
      });
      if (logFlushTimer.current === null)
        logFlushTimer.current = window.setTimeout(() => {
          const pending = pendingLogsRef.current;
          pendingLogsRef.current = [];
          logFlushTimer.current = null;
          setLogs((current) => appendLogBatch(current, pending));
          // Reuse the normal view unless a visible entry is added or evicted.
          setNormalLogs((current) => appendNormalLogBatch(current, pending));
        }, 100);
    },
    [],
  );
  const setNotice = useCallback((message: string | null, error = false, details?: string) => {
    setCurrentNotice(message ? { message, error, details } : null);
    if (message) appendLog(error ? "error" : "info", message, "ui.notice", true, true, false, details ? { reason: details } : undefined);
  }, [appendLog]);
  const clearLogs = useCallback(() => {
    if (logFlushTimer.current !== null) window.clearTimeout(logFlushTimer.current);
    logFlushTimer.current = null;
    pendingLogsRef.current = [];
    setLogs([]);
    setNormalLogs([]);
  }, []);
  useEffect(() => () => {
    if (logFlushTimer.current !== null) window.clearTimeout(logFlushTimer.current);
    logFlushTimer.current = null;
  }, []);
  const updateFrame = useCallback(
    (nextFrame: CaptureFrame) => {
      const sequence = ++frameLoadSequence.current;
      setFrame(nextFrame);
      if (nextFrame.path)
        void bridge
          .readDebugFrame(nextFrame.path)
          .then((imageUrl) => {
            if (sequence === frameLoadSequence.current)
              setFrame({ ...nextFrame, imageUrl });
          })
          .catch((error) =>
            appendLog(
              "warning",
              translations[languageRef.current].readFrameFailed(
                asMessage(error),
              ),
              "debug",
            ),
          );
    },
    [appendLog],
  );
  const run = useCallback(
    async (label: string, action: () => Promise<void>) => {
      const current = translations[languageRef.current];
      try {
        await action();
        appendLog("info", current.actionSent(label), "ui");
        setNotice(current.actionNotice(label));
        return true;
      } catch (error) {
        const message = current.actionFailed(label, asMessage(error));
        appendLog("error", message, "ui");
        setNotice(current.actionFailed(label, ""), true, asMessage(error));
        return false;
      }
    },
    [appendLog],
  );
  const sendEngineCommand = useCallback(
    async (label: string, command: Record<string, unknown>) => {
      const previousQueue = requestedTaskQueueRef.current;
      const type = command.type;
      if (type === "start_task" || type === "start_tasks") {
        if (taskStartRequest.current) return false;
        taskStartRequest.current = true; setTaskStartPending(true);
        originalStart.current = {label, command};
      }
      if (type === "start_task" && typeof command.task === "string") {
        selectedTaskRef.current = command.task;
        requestedTaskQueueRef.current = [command.task];
      } else if (type === "start_tasks" && Array.isArray(command.tasks))
        requestedTaskQueueRef.current = command.tasks.filter(
          (task): task is string => typeof task === "string",
        );
      const sent = await run(label, () => bridge.sendEngineCommand(command));
      if (!sent && (type === "start_task" || type === "start_tasks")) {
        requestedTaskQueueRef.current = previousQueue;
        originalStart.current = null;
        taskStartRequest.current = false; setTaskStartPending(false);
      }
      return sent;
    },
    [run],
  );
  const refreshSnapshot = useCallback(async () => {
    try {
      setSnapshot(await bridge.getEngineSnapshot());
      setSnapshotError("");
    } catch (error) {
      setSnapshotError(asMessage(error));
      appendLog(
        "debug",
        translations[languageRef.current].snapshotFailed(asMessage(error)),
        "ui",
      );
    }
  }, [appendLog]);
  const lifecycle = useCallback(async (action: "start" | "stop" | "restart") => {
    if (lifecycleRequest.current && (action !== "stop" || lifecycleRequest.current === "stop")) return;
    const preceding = lifecyclePromise.current;
    lifecycleRequest.current = action; setLifecyclePending(action);
    const operation = (async () => {
      // A later Stop must win over an in-flight restart's eventual Start.
      if (action === "stop") await preceding;
      await run(translations[languageRef.current].dashboard[action], async () => {
        await ({start: bridge.startEngine, stop: bridge.stopEngine, restart: bridge.restartEngine})[action]();
        await refreshSnapshot();
      });
    })();
    lifecyclePromise.current = operation;
    try { await operation; }
    finally { if (lifecycleRequest.current === action) { lifecycleRequest.current = null; setLifecyclePending(null); } }
  }, [run, refreshSnapshot]);
  useEffect(() => {
    let disposed = false;
    setSettingsLoadError("");
    void bridge
      .loadSettings()
      .then((loaded) => {
        if (disposed) return;
        const enabled = new Set(
          (loaded.tasks?.enabled ?? defaults.tasks.enabled).map((id) =>
            id === "home_book" ? "blackjack" : id,
          ),
        );
        setTasks(initialTasks.map((task) => ({ ...task, enabled: enabled.has(task.id) })));
        const journalState = hydrateJournal(loaded);
        const hydrated: Settings = {
          ...defaults,
          ...loaded,
          tasks: { enabled: initialTasks.filter((task) => enabled.has(task.id)).map((task) => task.id) },
          app: { ...defaults.app, ...loaded.app },
          engine: { ...defaults.engine, ...loaded.engine },
          game_window: { ...defaults.game_window, ...loaded.game_window },
          capture: { ...defaults.capture, ...loaded.capture },
          hotkeys: { ...DEFAULT_HOTKEYS, ...loaded.hotkeys },
          overlay: { ...defaults.overlay, ...loaded.overlay },
          vision: { ...defaults.vision, ...loaded.vision },
          automation: { ...defaults.automation, ...loaded.automation },
          debug: { ...defaults.debug, ...loaded.debug },
          journal: journalState.run,
          journal_view: journalState.view,
        };
        persistedSettingsRef.current = JSON.stringify(hydrated);
        savedEngineSettingsRef.current = JSON.stringify(engineSettingsPayload(hydrated));
        const legacyJournal = loaded.journal as unknown as Record<string, unknown> | undefined;
        if (legacyJournal && (!loaded.journal_view || "season" in legacyJournal)) {
          void bridge.saveSettings(hydrated).catch(() => undefined);
          void bridge.sendEngineCommand({type: "reload_settings", settings: engineSettingsPayload(hydrated)}).catch(() => undefined);
        }
        setSettings(hydrated);
        setSettingsLoaded(true);
        appendLog("info", hydrated.app.language === "zh-CN" ? "配置加载完成" : "Configuration loaded", "settings", true);
      })
      .catch(error => { if (!disposed) setSettingsLoadError(asMessage(error)); });
    return () => { disposed = true; };
  }, [appendLog, settingsLoadAttempt]);
  useEffect(() => {
    void refreshSnapshot();
    setEventError("");
    let dispose: (() => void) | undefined;
    let disposed = false;
    void bridge
      .onEngineEvent((event: EngineEvent) => {
        if (["task_started", "task_paused", "task_finished"].includes(event.type ?? "") || (event.type === "task_preflight" && event.for_start === true && event.ok === false) || (event.type === "error" && !event.recoverable)) {
          taskStartRequest.current = false; setTaskStartPending(false);
        }
        const current = translations[languageRef.current];
        if (event.type === "task_started" && event.task_id) {
          selectedTaskRef.current = event.task_id;
          progressStagesRef.current.delete(event.task_id);
        }
        const stageMessage = progressLog(event, current.progress.stages, progressStagesRef.current);
        if (event.source === "engine.lifecycle" && event.engine_status) {
          setSnapshot((previous) => ({ ...previous, status: event.engine_status }));
          if (event.engine_status !== "starting" && event.engine_status !== "stopping")
            void refreshSnapshot();
        }
        const level: LogLevel =
          event.type === "error"
            ? "error"
            : event.level &&
                ["debug", "info", "warning", "error"].includes(event.level)
              ? event.level
              : "info";
        const eventMessage =
          stageMessage ??
          (event.type === "failure_capture" ? (languageRef.current === "zh-CN"
            ? (event.saved ? `失败截图已保存（拍摄于 ${event.captured_at}，可能早于失败）：${event.path}` : event.reason === "no_recent_frame" ? "未保存失败截图：没有可用的 WGC 游戏窗口画面。" : "失败截图保存失败，任务停止或恢复操作不受影响。")
            : (event.saved ? `Failure image saved (captured at ${event.captured_at}, possibly before the failure): ${event.path}` : event.reason === "no_recent_frame" ? "No failure image saved: no WGC game-window frame was available." : "Could not save the failure image; stopping or recovering the task remains available.")) : undefined) ??
          (event.type === "ready" ? `${current.engine} ${current.states.idle}` : undefined) ??
          (event.type === "task_finished" ? current.finishedEvent(current.progress.results[event.reason as keyof typeof current.progress.results] ?? event.reason ?? "?") : undefined) ??
          event.message ??
          (event.type === "task_state"
            ? current.taskEvent(event.state ?? "?")
            : event.type === "state_transition"
              ? current.transitionEvent(event.from ?? "?", event.to ?? "?")
              : event.type === "task_paused"
                ? current.taskEvent(current.taskStates.paused)
                : event.type === "task_resumed"
                  ? current.taskEvent(current.taskStates.running)
                  : (event.type ?? current.receivedEvent));
        const important =
          event.data?.important === true ||
          stageMessage !== null ||
          event.type === "ready" ||
          event.type === "task_paused" ||
          event.type === "task_resumed" ||
          event.type === "failure_capture" ||
          event.type === "task_finished";
        appendLog(level, eventMessage, event.source ?? event.task_id ?? event.type ?? "engine", important, false, isWindowDiagnostic(event), logDetails(event));
        if (event.type === "heartbeat") {
          setSnapshot((current) =>
            current.status === (event.engine_status ?? current.status) &&
            current.taskStatus === (event.task_status ?? current.taskStatus)
              ? current
              : {
                  ...current,
                  status: event.engine_status ?? current.status,
                  taskStatus: event.task_status ?? current.taskStatus,
                },
          );
          if (event.task_status === "paused" || event.task_status === "running")
            setTasks((current) => {
              if (!current.some((task) => (task.status === "running" || task.status === "paused") && task.status !== event.task_status))
                return current;
              return current.map((task) =>
                task.status === "running" || task.status === "paused"
                  ? { ...task, status: event.task_status as TaskItem["status"] }
                  : task,
              );
            });
        }
        if (event.type === "window_diagnostics") {
          setWindowInfo(event);
          if (event.found) setDiagnosticError(null);
        }
        if (
          (event.type === "heartbeat" || event.type === "window_health") &&
          typeof event.found === "boolean"
        )
          setWindowInfo(event);
        if (event.type === "debug_frame")
          updateFrame({
            path: event.path,
            width: event.width,
            height: event.height,
            state: event.state,
            source: event.source,
            captured_at: event.captured_at,
            capture_ms: event.capture_ms,
            file_size: event.file_size,
            region: event.region,
            hwnd: event.hwnd,
            request_id: event.request_id,
          });
        if (event.type === "debug_frame") setDiagnosticError(null);
        if (
          event.type === "error" &&
          [
            "WINDOW_NOT_FOUND",
            "WINDOW_INVALID",
            "CAPTURE_FAILED",
            "TEMPLATE_NOT_FOUND",
          ].includes(event.code ?? "")
        ) {
          setDiagnosticError(event);
          setNotice(event.message ?? event.code ?? current.receivedEvent, true);
        }
        if (event.type === "template_match")
          setTemplateMatch({
            template: event.template,
            found: event.found,
            confidence: event.confidence,
            bbox: event.bbox,
            threshold: event.threshold,
          });
        if (event.type === "planned_action") {
          setLastPlannedAction(event);
          if (event.action === "input_test_enabled")
            setDeveloperInputEnabled(Boolean(event.enabled));
        }
        if (
          event.type === "task_started" ||
          event.type === "task_paused" ||
          event.type === "task_resumed" ||
          event.type === "task_finished"
        )
          setTaskControlEvent((previous) => ({
            revision: previous.revision + 1,
            type: event.type as TaskControlEvent["type"],
            taskId: event.task_id,
          }));
        if (
          event.type === "task_state" ||
          event.type === "state_transition" ||
          event.type === "task_paused" ||
          event.type === "task_resumed" ||
          event.type === "task_finished"
        )
          setRuntimeEvent(event);
        if (event.type === "task_state")
          setTasks((current) =>
            current.map((task) =>
              task.status === "running" || task.status === "paused"
                ? { ...task, status: event.state === "paused" ? "paused" : "running" }
                : task,
            ),
          );
        if (event.type === "task_paused") {
          setProgress(previous => previous && {...previous, pauseReason: event.reason ?? "user_paused", nextAction: "review_and_resume"});
          setTasks((current) =>
            current.map((task) =>
              task.id === event.task_id ||
              (!event.task_id && (task.status === "running" || task.status === "paused"))
                ? { ...task, status: "paused" }
                : task,
            ),
          );
          setSnapshot((current) => ({
            ...current,
            status: "paused",
            taskStatus: "paused",
            lastError: event.message ?? event.reason ?? current.lastError,
          }));
          setNotice(
            event.message ??
            (event.reason === "user_paused"
              ? current.taskEvent(current.taskStates.paused)
              : event.reason ?? current.receivedEvent),
          );
        }
        if (event.type === "task_resumed") {
          setProgress(previous => previous && {...previous, pauseReason: null});
          setTasks((current) =>
            current.map((task) =>
              task.id === event.task_id ||
              (!event.task_id && task.status === "paused")
                ? { ...task, status: "running" }
                : task,
            ),
          );
          setSnapshot((current) => ({
            ...current,
            status: "running",
            taskStatus: "running",
            lastError: null,
          }));
        }
        if (event.type === "task_started" && event.task_id) {
          activeTaskIdRef.current = event.task_id;
          if (!requestedTaskQueueRef.current.includes(event.task_id))
            requestedTaskQueueRef.current = [event.task_id];
          setProgress({ taskId: event.task_id, stage: "running", role: null, completedCycles: 0 });
          if (event.task_id === "journal")
            setJournalProgress((current) => current ?? { task_id: "journal", stage: "prepare" });
        }
        if (event.type === "task_preflight") {
          setPreflight(event.ok === true && event.for_start === true ? null : event);
          if (event.ok === true && event.for_start === true) originalStart.current = null;
          if (event.ok === false && event.for_start === true) {
            requestedTaskQueueRef.current = [];
            setTaskControlEvent(previous => ({revision: previous.revision + 1, type: "task_preflight"}));
          }
        }
        const feedback = event.type === "heartbeat" ? event.task_feedback as EngineEvent | undefined : event;
        if ((event.type === "task_progress" || event.type === "heartbeat") && feedback?.task_id) {
          const nextProgress: TaskProgress = {
            taskId: feedback.task_id,
            stage: feedback.stage ?? "running",
            role: feedback.role ?? null,
            completedCycles: feedback.completed_cycles ?? 0,
            taskElapsed: Number(feedback.task_elapsed_seconds ?? 0),
            stageElapsed: Number(feedback.stage_elapsed_seconds ?? 0),
            pauseReason: feedback.pause_reason as string | null,
            nextAction: feedback.next_action as string | undefined,
          };
          setProgress((previous) =>
            previous && previous.taskId === nextProgress.taskId &&
            previous.stage === nextProgress.stage && previous.role === nextProgress.role &&
            previous.completedCycles === nextProgress.completedCycles && previous.taskElapsed === nextProgress.taskElapsed && previous.stageElapsed === nextProgress.stageElapsed && previous.pauseReason === nextProgress.pauseReason && previous.nextAction === nextProgress.nextAction
              ? previous : nextProgress,
          );
          if (feedback.task_id === "journal")
            setJournalProgress({ ...(feedback as unknown as JournalTaskProgress), task_id: "journal" });
        }
        if (event.type === "task_started" && event.task_id)
          setTasks((current) =>
            {
              const activeIndex = requestedTaskQueueRef.current.indexOf(event.task_id ?? "");
              const queuedIds = new Set(
                activeIndex >= 0
                  ? requestedTaskQueueRef.current.slice(activeIndex + 1)
                  : [],
              );
              return current.map((task) => ({
                ...task,
                status: task.id === event.task_id
                  ? "running"
                  : queuedIds.has(task.id)
                    ? "queued"
                    : "idle",
              }));
            },
          );
        if (event.type === "task_finished") {
          const finishedTaskId = activeTaskIdRef.current;
          const finishedIndex = finishedTaskId
            ? requestedTaskQueueRef.current.indexOf(finishedTaskId)
            : -1;
          requestedTaskQueueRef.current = event.reason === "completed" && finishedIndex >= 0
            ? requestedTaskQueueRef.current.slice(finishedIndex + 1)
            : [];
          activeTaskIdRef.current = null;
          setProgress((current) => current && { ...current, pauseReason: null, result: event.reason ?? "finished" });
          setTasks((current) =>
            {
              const queuedIds = new Set(requestedTaskQueueRef.current);
              return current.map((task) => ({
                ...task,
                status: queuedIds.has(task.id) ? "queued" : "idle",
              }));
            },
          );
          setSnapshot((current) => ({ ...current, taskStatus: "idle" }));
        }
        if (event.type === "error" && !event.recoverable)
          setSnapshot((current) =>
            current.taskStatus === "running" || current.taskStatus === "paused"
              ? { ...current, status: "paused", taskStatus: "paused", lastError: event.message ?? current.lastError }
              : { ...current, status: "error", lastError: event.message ?? current.lastError },
          );
      })
      .then((unlisten) => {
        if (disposed) void unlisten();
        else dispose = unlisten;
      })
      .catch(error => { if (!disposed) setEventError(asMessage(error)); });
    const timer = window.setInterval(() => void refreshSnapshot(), 5_000);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      dispose?.();
    };
  }, [appendLog, refreshSnapshot, updateFrame, connectionAttempt]);
  useEffect(() => {
    let dispose: (() => void) | undefined;
    let disposed = false;
    void bridge
      .onHotkey(({ action }) => {
        if (action !== "start" && action !== "stop") return;
        const command = hotkeyCommand(action, engineStatusRef.current, selectedTaskRef.current);
        if (!command) return;
        const label = translations[languageRef.current].settings.hotkeyAction[action];
        void sendEngineCommand(label, command);
      })
      .then((unlisten) => {
        if (disposed) void unlisten();
        else dispose = unlisten;
      })
      .catch((error) => appendLog("error", asMessage(error), "hotkeys"));
    return () => {
      disposed = true;
      dispose?.();
    };
  }, [appendLog, sendEngineCommand]);
  useEffect(() => {
    let dispose: (() => void) | undefined;
    let disposed = false;
    void bridge
      .onOverlayState(setOverlayState)
      .then((unlisten) => {
        if (disposed) void unlisten();
        else dispose = unlisten;
      })
      .catch((error) => appendLog("error", asMessage(error), "overlay"));
    // The setup-time event may fire before this listener exists; fetch the current state once.
    void bridge.getOverlayState().then(setOverlayState).catch(() => undefined);
    return () => {
      disposed = true;
      dispose?.();
    };
  }, [appendLog]);
  useEffect(() => {
    if (!settingsLoaded || startupHandled.current) return;
    startupHandled.current = true;
    if (settings.app.launch_engine_on_start)
      void lifecycle("start");
  }, [settingsLoaded, settings.app.launch_engine_on_start, lifecycle]);
  useEffect(() => {
    document.documentElement.dataset.theme = settings.app.theme;
    document.documentElement.style.colorScheme = settings.app.theme === "system" ? "light dark" : settings.app.theme;
  }, [settings.app.theme]);
  useEffect(() => { document.documentElement.lang = language; }, [language]);
  useEffect(() => {
    if (!settingsLoaded) return;
    void bridge
      .setPowerPrevention(settings.app.prevent_system_sleep, settings.app.prevent_display_sleep)
      .catch((error) => {
        appendLog("error", asMessage(error), "power");
      });
  }, [
    appendLog,
    settingsLoaded,
    settings.app.prevent_system_sleep,
    settings.app.prevent_display_sleep,
  ]);
  useEffect(() => {
    if (!settingsLoaded) return;
    let superseded = false;
    const timer = window.setTimeout(() => {
      const save = async () => {
        if (superseded || supportBusyRef.current) return;
        try {
          const nextSettings = { ...settings, tasks: { enabled: enabledTaskIds ? enabledTaskIds.split(",") : [] } };
          const serialized = JSON.stringify(nextSettings);
          if (persistedSettingsRef.current !== serialized) {
            let hotkeysChanged = true;
            try {
              const previous = JSON.parse(persistedSettingsRef.current) as Settings;
              hotkeysChanged =
                JSON.stringify(previous.hotkeys) !== JSON.stringify(nextSettings.hotkeys);
            } catch {
              // No persisted snapshot yet; still confirm registration once.
            }
            await bridge.saveSettings(nextSettings);
            persistedSettingsRef.current = serialized;
            if (hotkeysChanged) {
              try {
                await bridge.reloadHotkeys();
              } catch (error) {
                const message =
                  languageRef.current === "zh-CN"
                    ? `全局快捷键注册失败：${asMessage(error)}`
                    : `Global shortcut registration failed: ${asMessage(error)}`;
                appendLog("error", message, "hotkeys");
                if (!superseded) setNotice(message, true);
              }
            }
          }
          if (superseded) return;
          const serializedEngineSettings = JSON.stringify(engineSettingsPayload(nextSettings));
          const engineSettingsChanged = savedEngineSettingsRef.current !== serializedEngineSettings;
          if (
            engineSettingsChanged &&
            !["stopped", "starting", "stopping", "error"].includes(
              engineStatusRef.current,
            )
          ) {
            await bridge.sendEngineCommand({
              type: "reload_settings",
              settings: engineSettingsPayload(nextSettings),
            });
          }
          savedEngineSettingsRef.current = serializedEngineSettings;
          if (!superseded) {
            setSettingsSaveError(null);
            if (engineSettingsChanged) setSavedToast({ id: Date.now(), leaving: false });
          }
        } catch (error) {
          const message = translations[languageRef.current].actionFailed(
            translations[languageRef.current].nav.settings,
            asMessage(error),
          );
          appendLog("error", message, "settings");
          if (!superseded) {
            const next = {...settings, tasks: {enabled: enabledTaskIds ? enabledTaskIds.split(",") : []}};
            setSettingsSaveError({message: asMessage(error), saved: persistedSettingsRef.current === JSON.stringify(next)});
            setNotice(translations[languageRef.current].actionFailed(translations[languageRef.current].nav.settings, ""), true, asMessage(error));
          }
        }
      };
      settingsSaveQueueRef.current = settingsSaveQueueRef.current.then(save, save);
    }, 250);
    return () => { superseded = true; window.clearTimeout(timer); };
  }, [appendLog, settings, settingsLoaded, enabledTaskIds, supportRevision]);
  useLayoutEffect(() => {
    const workspace = workspaceRef.current;
    const banner = workspace?.querySelector<HTMLElement>(".topbar");
    const toast = savedToastRef.current;
    if (!workspace || !banner || !toast) return;
    let frame = 0;
    const position = () => {
      frame = 0;
      toast.style.top = `${Math.max(workspace.getBoundingClientRect().top, banner.getBoundingClientRect().bottom) + 8}px`;
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(position); };
    position();
    workspace.addEventListener("scroll", schedule, { passive: true });
    const resize = new ResizeObserver(schedule);
    resize.observe(workspace);
    resize.observe(banner);
    return () => { workspace.removeEventListener("scroll", schedule); resize.disconnect(); cancelAnimationFrame(frame); };
  }, [savedToast?.id]);
  useEffect(() => {
    if (!savedToast || savedHovered || savedFocused) return;
    const exit = window.setTimeout(() => setSavedToast((value) => value ? { ...value, leaving: true } : null), 2000);
    const remove = window.setTimeout(() => setSavedToast(null), window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 2000 : 2500);
    return () => { window.clearTimeout(exit); window.clearTimeout(remove); };
  }, [savedToast?.id, savedHovered, savedFocused]);
  useEffect(() => {
    document.title = t.about.name;
  }, [t.about.name]);
  useLayoutEffect(() => {
    if (!document.hasFocus()) return;
    if (document.activeElement?.closest(".sidebar nav")) return;
    const heading = workspaceRef.current?.querySelector<HTMLElement>(page === "launcher" ? ".launcher-choose" : ".topbar h1");
    if (heading) { if (heading.tagName !== "BUTTON") heading.tabIndex = -1; heading.focus({preventScroll: true}); }
  }, [page]);
  useEffect(
    () => () => {
      if (pageTransitionTimer.current !== null)
        window.clearTimeout(pageTransitionTimer.current);
    },
    [],
  );
  const navigate = useCallback(
    (nextPage: Page) => {
      if (supportBusyRef.current) return;
      pendingPageRef.current = nextPage;
      if (nextPage === page) {
        if (pageTransitionTimer.current !== null) {
          window.clearTimeout(pageTransitionTimer.current);
          pageTransitionTimer.current = null;
          setPagePhase("enter");
        }
        return;
      }
      setPageDirection(nav.findIndex((item) => item.id === nextPage) > nav.findIndex((item) => item.id === page) ? 1 : -1);
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        setPage(nextPage);
        setPagePhase("idle");
        workspaceRef.current?.scrollTo({ top: 0 });
        return;
      }
      if (pageTransitionTimer.current !== null) return;
      setPagePhase("leave");
      pageTransitionTimer.current = window.setTimeout(() => {
        setPage(pendingPageRef.current);
        setPagePhase("enter");
        pageTransitionTimer.current = null;
        window.requestAnimationFrame(() =>
          workspaceRef.current?.scrollTo({ top: 0, behavior: "instant" }),
        );
      }, 160);
    },
    [page],
  );
  useEffect(() => {
    if (
      !settings.app.developer_mode &&
      page === "runtime"
    ) {
      setPage("settings");
      setPagePhase(window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "idle" : "enter");
      workspaceRef.current?.scrollTo({ top: 0 });
    }
  }, [page, settings.app.developer_mode]);
  const actions = {
    start: () => { void lifecycle("start"); },
    stop: () => { void lifecycle("stop"); },
    restart: () => { if (tasks.some(task => task.status !== "idle")) setRestartPrompt(true); else void lifecycle("restart"); },
  };
  const journalRecognition = useJournalRecognition({ ...defaultJournalSettings, ...settings.journal_view }, page === "journal", settingsLoaded,
    () => {
      if (supportBusyRef.current || document.querySelector("dialog:modal:not(.journal-full-preview)")) {
        appendLog("info", language === "zh-CN" ? "识图未启动：请先关闭当前对话框或完成设置操作。" : "Recognition not started: close the dialog or finish the settings operation first.", "journal.recognition", true);
        return false;
      }
      // This changes only WebView content. Never show/activate the native window.
      if (pageTransitionTimer.current !== null) { window.clearTimeout(pageTransitionTimer.current); pageTransitionTimer.current = null; }
      pendingPageRef.current = "journal";
      setPage("journal"); setPagePhase("idle");
      return true;
    }, message => setNotice(message, true), difficulty => {
      setSettings(current => ({ ...current, journal_view: { ...defaultJournalSettings, ...current.journal_view, difficulty } }));
    });
  const content = {
    dashboard: (
      <Dashboard
        pending={lifecyclePending}
        progress={progress}
        language={language}
        snapshot={snapshot}
        tasks={tasks}
        logs={logs}
        onStart={actions.start}
        onStop={actions.stop}
        onRestart={actions.restart}
        onNavigate={navigate}
      />
    ),
    tasks: (
      <Tasks
        startPending={taskStartPending}
        language={language}
        tasks={tasks}
        onChange={setTasks}
        settings={settings}
        setSettings={setSettings}
        taskControlEvent={taskControlEvent}
        onCommand={sendEngineCommand}
      />
    ),
    launcher: <GameLauncher language={language} appSettings={settings.app} onAppSettingsChange={(app) => setSettings((current) => ({...current, app}))} executablePath={settings.game_window.executable_path}
      onLog={(message) => appendLog("info", message, "launcher", true)}
      onExecutableChange={(executable_path) => setSettings((previous) => ({ ...previous, game_window: { ...previous.game_window, executable_path } }))} />,
    journal: <JournalPage language={language} settings={{ ...defaultJournalSettings, ...settings.journal_view }} onSettingsChange={(journal) => setSettings((previous) => ({ ...previous, journal_view: journal }))}
      onLog={message => appendLog("info", message, "journal.recognition", true)}
      recognition={journalRecognition.view} onRecognize={() => void journalRecognition.start()} onCancelRecognition={journalRecognition.cancel} shortcut={settings.app.recognition_hotkey} floorShortcut={settings.app.floor_hotkey}
      journalEvent={journalProgress} journalStatus={tasks.find((task) => task.id === "journal")?.status ?? "idle"} onCommand={sendEngineCommand}
      onNotice={setNotice} />,
    runtime: (
      <Runtime
        language={language}
        snapshot={snapshot}
        runtimeEvent={runtimeEvent}
        onRefresh={refreshSnapshot}
        onCommand={sendEngineCommand}
      />
    ),
    debug: (
      <Debug
        language={language}
        windowInfo={windowInfo}
        frame={frame}
        diagnosticError={diagnosticError}
        templateMatch={templateMatch}
        lastPlannedAction={lastPlannedAction}
        developerInputEnabled={developerInputEnabled}
        appendLog={appendLog}
        setNotice={setNotice}
      />
    ),
    logs: (
      <Logs language={language} entries={settings.app.developer_mode ? logs : normalLogs} verbose={settings.app.developer_mode} onClear={clearLogs} />
    ),
    settings: (<SettingsPage
      language={language}
      onNotice={setNotice}
      overlayState={overlayState}
      settings={{ ...settings, tasks: { enabled: enabledTaskIds ? enabledTaskIds.split(",") : [] } }}
      setSettings={value => { if (!supportBusyRef.current) setSettings(value); }}
      support={<SupportPanel language={language} taskActive={tasks.some(task => task.status === "running" || task.status === "paused")} onNotice={setNotice}
        includeImages={settings.app.diagnostic_images}
        onIncludeImagesChange={diagnostic_images => setSettings(current => ({...current, app: {...current.app, diagnostic_images}}))}
        withSettings={async action => {
          supportBusyRef.current = true;
          setSupportBusy(true);
          try {
            await settingsSaveQueueRef.current;
            const next = {...settings, tasks: {enabled: enabledTaskIds ? enabledTaskIds.split(",") : []}};
            await bridge.saveSettings(next);
            persistedSettingsRef.current = JSON.stringify(next);
            const engineSerialized = JSON.stringify(engineSettingsPayload(next));
            if (engineSerialized !== savedEngineSettingsRef.current && !["stopped", "starting", "stopping", "error"].includes(engineStatusRef.current)) {
              await bridge.sendEngineCommand({type: "reload_settings", settings: engineSettingsPayload(next)});
            }
            savedEngineSettingsRef.current = engineSerialized;
            await action();
          } finally { supportBusyRef.current = false; setSupportBusy(false); setSupportRevision(value => value + 1); }
        }}
        onRestored={restored => {
          const journalState = hydrateJournal(restored);
          const hydrated = {...restored, hotkeys: {...DEFAULT_HOTKEYS, ...restored.hotkeys}, journal: journalState.run, journal_view: journalState.view};
          persistedSettingsRef.current = JSON.stringify(hydrated);
          savedEngineSettingsRef.current = JSON.stringify(engineSettingsPayload(hydrated));
          setSettings(hydrated);
          setTasks(current => current.map(task => ({...task, enabled: hydrated.tasks.enabled.includes(task.id), status: "idle"})));
          setProgress(null); setPreflight(null);
          void refreshSnapshot();
        }} />}
    />),
  }[page];
  const visibleNav = nav.filter(
    (item) =>
      settings.app.developer_mode ||
      item.id !== "runtime",
  );
  return (
    <>
      <WindowTitleBar language={language} />
      {restartPrompt && createPortal(<dialog ref={restartDialog} data-closing={restartClosing || undefined} className="update-dialog" aria-labelledby="restart-title" onCancel={event => {event.preventDefault(); closeRestart();}}>
        <h2 id="restart-title">{language === "zh-CN" ? "重启自动化服务？" : "Restart automation service?"}</h2><p>{language === "zh-CN" ? "当前任务和队列会中断。重启完成后需要重新启动任务。" : "This interrupts the current task and queue. Start your tasks again after restarting."}</p>
        <footer className="update-actions"><button autoFocus onClick={() => closeRestart()}>{language === "zh-CN" ? "取消" : "Cancel"}</button><button className="primary" onClick={() => closeRestart(() => {void lifecycle("restart");})}>{language === "zh-CN" ? "确认重启" : "Restart service"}</button></footer>
      </dialog>, document.body)}
      {savedToast && <div ref={savedToastRef} className={`settings-saved-toast${savedToast.leaving ? " leaving" : ""}`} role="status" tabIndex={0}
        onMouseEnter={() => {setSavedHovered(true); setSavedToast(value => value && {...value, leaving: false});}} onMouseLeave={() => setSavedHovered(false)}
        onFocus={() => {setSavedFocused(true); setSavedToast(value => value && {...value, leaving: false});}} onBlur={() => setSavedFocused(false)}><span className="saved-check" aria-hidden="true">✓</span>{language === "zh-CN" ? "设置已保存" : "Settings saved"}</div>}
      <main className="shell">
        <aside className="sidebar">
          <nav style={{ "--nav-index": visibleNav.findIndex((item) => item.id === page) } as CSSProperties}>
            {visibleNav.map((item) => (
              <button
                key={item.id}
                disabled={supportBusy}
                className={page === item.id ? "nav-item active" : "nav-item"}
                aria-current={page === item.id ? "page" : undefined}
                onClick={() => navigate(item.id)}
              >
                <span><Icon name={item.icon} className="nav-icon" /></span>
                {t.nav[item.id]}
              </button>
            ))}
          </nav>
          <div className="sidebar-bottom">
            <div className="sidebar-footer" title={`${t.localConsole}\n${t.localOnly}\nv${appVersion}`}>
              <span className={`local-status-dot ${engineState(snapshot)}`} />
              <span className="local-status-copy">
                <strong>{t.localConsole}</strong>
                <small>{t.localOnly}</small>
              </span>
              <b>v{appVersion}</b>
            </div>
          </div>
        </aside>
        <section className={`workspace${page === "launcher" ? " workspace-launcher" : ""}`} ref={workspaceRef}>
          <header className="topbar">
            <div key={page} className="page-heading">
              <h1>{t.nav[page]}</h1>
              <p>IdentityV Assistant</p>
            </div>
            <div className="engine-status">
              <span className={`dot ${engineState(snapshot)}`} />
              <span key={eventError || snapshotError ? "unavailable" : engineState(snapshot)} className="status-label">{eventError || snapshotError ? (language === "zh-CN" ? "状态不可用" : "Status unavailable") : `${t.engine} ${stateLabel(engineState(snapshot), language)}`}</span>
            </div>
          </header>
          {visibleNotice && (
            <div className={`notice-slot${notice ? "" : " is-leaving"}`}><div className="notice-clip">
            <div className={`notice${visibleNotice.error ? " notice-error" : ""}${notice ? "" : " notice-leave"}`} role={visibleNotice.error ? "alert" : "status"}
              onMouseEnter={() => { if (dismissedNotice.current !== visibleNotice) { setNoticeHovered(true); setCurrentNotice(visibleNotice); } }}
              onMouseLeave={() => setNoticeHovered(false)}
              onFocusCapture={() => { if (dismissedNotice.current !== visibleNotice) { setNoticeFocused(true); setCurrentNotice(visibleNotice); } }}
              onBlurCapture={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setNoticeFocused(false); }}>
              <div className="notice-copy"><span>{messageLanguage(visibleNotice.message, language)}</span>{visibleNotice.details && <details><summary>{language === "zh-CN" ? "查看详情" : "View details"}</summary><p>{messageLanguage(visibleNotice.details, language)}</p></details>}</div>
              <button aria-label={t.closeNotice} onClick={() => { dismissedNotice.current = visibleNotice; setNotice(null); setNoticeHovered(false); setNoticeFocused(false); }}>
                ×
              </button>
            </div>
            </div></div>
          )}
          <div className={`page-content page-${page} page-${pagePhase}`} ref={element => { if (element) element.inert = pagePhase === "leave"; }} style={{ "--page-direction": pageDirection } as CSSProperties}
            onAnimationEnd={(event) => { if (event.target === event.currentTarget && event.animationName === "page-in") setPagePhase("idle"); }}>
            {(eventError || snapshotError) && <div className="persistent-feedback" role="alert"><div><strong>{language === "zh-CN" ? "状态连接失败，显示内容可能已过时" : "Status connection failed; displayed information may be outdated"}</strong><details><summary>{language === "zh-CN" ? "错误详情" : "Error details"}</summary><p>{messageLanguage(eventError || snapshotError, language)}</p></details></div><button onClick={() => setConnectionAttempt(value => value + 1)}>{language === "zh-CN" ? "重新连接" : "Reconnect"}</button></div>}
            {page === "settings" && settingsSaveError && <div className="persistent-feedback settings-save-error" role="alert"><div><strong>{settingsSaveError.saved ? (language === "zh-CN" ? "设置已保存，但引擎尚未应用" : "Settings saved, but not applied by the engine") : (language === "zh-CN" ? "尚未保存" : "Settings not saved")}</strong><p>{messageLanguage(settingsSaveError.message, language)}</p></div><button onClick={() => setSupportRevision(value => value + 1)}>{language === "zh-CN" ? "重试保存" : "Retry save"}</button></div>}
            <UpdatePanel settings={settings} loaded={settingsLoaded} expanded={page === "settings" && settingsLoaded}
              onSettingsChange={(app) => setSettings((previous) => ({ ...previous, app }))}
              onOpen={() => navigate("settings")} />
            {preflight && createPortal(<dialog ref={preflightDialog} data-closing={preflightClosing || undefined} className="update-dialog preflight-dialog" aria-labelledby="preflight-title"
              onCancel={(event) => { event.preventDefault(); if (!preflightBusy) closePreflight(); }}>
              <button className="update-dialog-close" disabled={preflightBusy} aria-label={language === "zh-CN" ? "关闭启动检查" : "Close task preflight"} onClick={() => closePreflight()}>×</button>
              <h2 id="preflight-title">{language === "zh-CN" ? "任务启动检查" : "Task preflight"}</h2>
              <p role={preflight.ok ? "status" : "alert"}>{({ready: ["检查通过，可以启动任务。", "Checks passed. Ready to start."], window_missing: ["未找到游戏窗口，请先启动游戏。", "Game window not found. Start the game first."], window_unresponsive: ["游戏窗口无响应，请等待恢复。", "Game window is not responding. Wait for it to recover."], window_minimized: ["游戏窗口仍处于最小化，请还原后重试。", "Restore the minimized game window and retry."], capture_failed: ["无法获取游戏画面，请检查捕捉设置。", "Could not capture the game. Check capture settings."]}[preflight.code ?? ""] ?? ["检查未完成", "Checks incomplete"])[language === "zh-CN" ? 0 : 1]}</p>
              {Array.isArray(preflight.warnings) && preflight.warnings.length > 0 && <p>{language === "zh-CN" ? "窗口尺寸或前台状态与期望不同，任务仍会遵循现有窗口恢复规则。" : "Window size or focus differs; existing window recovery still applies."}</p>}
              <footer className="update-actions">
                <button disabled={preflightBusy} onClick={() => { setPreflightBusy(true); void run("Preflight", async () => { await bridge.taskPreflight(); }).finally(() => setPreflightBusy(false)); }}>{preflightBusy ? (language === "zh-CN" ? "检查中…" : "Checking…") : (language === "zh-CN" ? "重新检查" : "Check again")}</button>
                <button disabled={preflightBusy} onClick={() => closePreflight(() => navigate("debug"))}>{t.nav.debug}</button>
                {preflight.ok === true && originalStart.current && <button className="primary" disabled={preflightBusy || tasks.some(task => task.status !== "idle")} onClick={() => {
                  const original = originalStart.current;
                  if (original) closePreflight(() => { void sendEngineCommand(original.label, original.command); });
                }}>{language === "zh-CN" ? "启动原任务" : "Start requested task"}</button>}
                <button autoFocus disabled={preflightBusy} onClick={() => closePreflight()}>{language === "zh-CN" ? "关闭" : "Close"}</button>
              </footer>
            </dialog>, document.body)}
            {!settingsLoaded && ["settings", "tasks", "launcher", "journal"].includes(page) ? <section className="panel" role={settingsLoadError ? "alert" : "status"}><h2>{language === "zh-CN" ? "读取设置" : "Loading settings"}</h2><p>{settingsLoadError || (language === "zh-CN" ? "正在读取配置…" : "Reading configuration…")}</p>{settingsLoadError && <button onClick={() => setSettingsLoadAttempt(value => value + 1)}>{language === "zh-CN" ? "重新加载" : "Reload settings"}</button>}</section> : content}
          </div>
        </section>
      </main>
    </>
  );
}

function Dashboard({
  pending,
  progress,
  language,
  snapshot,
  tasks,
  logs,
  onStart,
  onStop,
  onRestart,
  onNavigate,
}: {
  pending: "start" | "stop" | "restart" | null;
  progress: TaskProgress | null;
  language: Language;
  snapshot: EngineSnapshot;
  tasks: TaskItem[];
  logs: LogEntry[];
  onStart: () => void;
  onStop: () => void;
  onRestart: () => void;
  onNavigate: (page: Page) => void;
}) {
  const t = translations[language].dashboard;
  const progressCopy = translations[language].progress;
  const state = engineState(snapshot);
  return (
    <>
      <div className="overview">
        <section className="panel overview-main">
          <header className="overview-head">
            <span className="eyebrow">{t.eyebrow}</span>
            <h2>{stateLabel(state, language)}</h2>
            <p>
              {snapshot.taskStatus && snapshot.taskStatus !== "idle"
                ? `${t.taskState}${statusLabel(snapshot.taskStatus as TaskItem["status"], language)}`
                : t.noTask}
            </p>
          </header>
          <dl className="overview-stats">
            <div>
              <dt>{t.process}</dt>
              <dd>{snapshot.pid ? `#${snapshot.pid}` : t.notStarted}</dd>
            </div>
            <div>
              <dt>{t.heartbeat}</dt>
              <dd>{snapshot.heartbeatAgeSeconds == null ? "—" : `${snapshot.heartbeatAgeSeconds.toFixed(1)} s`}</dd>
            </div>
            <div>
              <dt>{t.enabledTasks}</dt>
              <dd>{String(tasks.filter((task) => task.enabled).length)}</dd>
            </div>
            <div>
              <dt>{t.version}</dt>
              <dd>{snapshot.engineVersion ?? "—"}</dd>
            </div>
          </dl>
          <div className="overview-block">
            <div className="panel-title">
              <div>
                <h3>{t.overview}</h3>
                <p>{t.overviewHint}</p>
              </div>
              <button className="link-button" onClick={() => onNavigate("tasks")}>
                {t.manage}
              </button>
            </div>
            <div className="task-summary">
              {tasks.map((task) => (
                <div key={task.id} className="summary-row">
                  <span className={`task-indicator ${task.status}`} />
                  <span>{taskCopy(task, language)[0]}</span>
                  <small>{statusLabel(task.status, language)}</small>
                </div>
              ))}
            </div>
            {progress && <div className="overview-progress">
              <strong>{taskCopy(initialTasks.find((task) => task.id === progress.taskId) ?? initialTasks[0], language)[0]}</strong>
              <small className="progress-stage" key={`${progress.taskId}:${progress.stage}:${progress.result ?? ""}`} aria-live="polite">{progress.result ? (progressCopy.results[progress.result as keyof typeof progressCopy.results] ?? progress.result) : (progressCopy.stages[progress.stage as keyof typeof progressCopy.stages] ?? progress.stage)}</small>
              <small>{progressCopy.cycles}: {progress.completedCycles} · {progressCopy.role}: {progress.role ? progressCopy[progress.role] : progressCopy.unknown} · {Math.floor(progress.taskElapsed ?? 0)}s</small>
              {progress.pauseReason && <small>{language === "zh-CN" ? "暂停原因：" : "Paused: "}{progressCopy.results[progress.pauseReason as keyof typeof progressCopy.results] ?? (progress.pauseReason === "user_paused" ? (language === "zh-CN" ? "手动暂停" : "Paused by user") : progress.pauseReason)}</small>}
              {!progress.result && <small>{language === "zh-CN" ? "下一步：" : "Next: "}{({review_and_resume: ["检查原因后恢复任务", "Review the cause, then resume"], recover_window: ["等待窗口恢复", "Wait for window recovery"], wait_for_screen: ["等待目标画面并确认", "Wait for and confirm the expected screen"], observe_match: ["继续识别对局状态", "Continue observing the match"], recognize_and_continue: ["识别画面后继续", "Recognize the screen and continue"]}[progress.nextAction ?? "recognize_and_continue"] ?? ["等待识别结果", "Wait for recognition"])[language === "zh-CN" ? 0 : 1]}</small>}
            </div>}
          </div>
        </section>

        <aside className="overview-side">
          <section className="panel overview-log">
            <div className="panel-title">
              <div>
                <h3>{t.logs}</h3>
                <p>{t.logsHint}</p>
              </div>
              <button className="link-button" onClick={() => onNavigate("logs")}>
                {t.viewLogs}
              </button>
            </div>
            <ol className="log-peek">
              {logs.length ? logs.slice(-7).reverse().map((entry) => (
                <li key={entry.id} className={`log-peek-row ${entry.level}`}>
                  <time>{entry.at}</time>
                  <span>{messageLanguage(entry.message, language)}</span>
                </li>
              )) : <li className="log-peek-empty">{t.noLogs}</li>}
            </ol>
          </section>
          <div className="overview-actions">
            <button
              className="primary"
              disabled={!!pending || !["stopped", "error"].includes(state)}
              onClick={onStart}
            >
              {pending === "start" ? (language === "zh-CN" ? "启动中…" : "Starting…") : t.start}
            </button>
            <button
              disabled={pending === "stop" || (state === "stopped" && !pending) || state === "stopping"}
              onClick={onStop}
            >
              {pending === "stop" ? (language === "zh-CN" ? "停止中…" : "Stopping…") : t.stop}
            </button>
            <button disabled={!!pending || state === "starting" || state === "stopping"} onClick={onRestart}>
              {pending === "restart" ? (language === "zh-CN" ? "重启中…" : "Restarting…") : t.restart}
            </button>
          </div>
        </aside>
      </div>
    </>
  );
}
function Tasks({
  startPending,
  language,
  tasks,
  onChange,
  settings,
  setSettings,
  taskControlEvent,
  onCommand,
}: {
  startPending: boolean;
  language: Language;
  tasks: TaskItem[];
  onChange: (value: TaskItem[] | ((current: TaskItem[]) => TaskItem[])) => void;
  settings: Settings;
  setSettings: (value: Settings) => void;
  taskControlEvent: TaskControlEvent;
  onCommand: (label: string, command: Record<string, unknown>) => Promise<boolean>;
}) {
  const t = translations[language].tasks;
  const labels = translations[language].settings;
  const [editingTask, setEditingTask] = useState<string | null>(null);
  const [closingTask, setClosingTask] = useState<string | null>(null);
  useEffect(() => {
    if (!closingTask) return;
    const timer = window.setTimeout(() => setClosingTask(null),
      window.matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 280);
    return () => window.clearTimeout(timer);
  }, [closingTask]);
  const [pendingCommand, setPendingCommand] = useState<{
    type: "start" | "pause" | "resume" | "stop";
    afterRevision: number;
    taskId?: string;
  } | null>(null);
  const [overlayVisible, setOverlayVisible] = useState(false);
  const updateAutomation = (patch: Partial<Settings["automation"]>) =>
    setSettings({ ...settings, automation: { ...settings.automation, ...patch } });
  const updateJournal = (patch: Partial<JournalRunSettings>) =>
    setSettings({ ...settings, journal: { ...defaultJournalRunSettings, ...settings.journal, ...patch } });
  const timingFields = [
    ["screenshot_after_click_ms", labels.screenshotDelay, 0, 10000],
    ["click_after_detection_ms", labels.clickDelay, 0, 10000],
    ["click_position_jitter_px", labels.positionJitter, 1, 50],
    ["click_interval_jitter_ms", labels.intervalJitter, 1, 2000],
    ["click_duration_jitter_ms", labels.durationJitter, 1, 2000],
  ] as const;
  const update = (id: string, patch: Partial<TaskItem>) =>
    onChange((current) =>
      current.map((task) => (task.id === id ? { ...task, ...patch } : task)),
    );
  const enabledTasks = tasks.filter((task) => task.enabled);
  const hasActiveTask = tasks.some((task) => task.status !== "idle");
  const commandPending = pendingCommand !== null || startPending;
  useEffect(() => {
    if (!pendingCommand || taskControlEvent.revision <= pendingCommand.afterRevision)
      return;
    if (
      (pendingCommand.type === "start" && ["task_started", "task_paused", "task_finished", "task_preflight"].includes(taskControlEvent.type)) ||
      (pendingCommand.type === "pause" && ["task_paused", "task_finished"].includes(taskControlEvent.type)) ||
      (pendingCommand.type === "resume" && ["task_resumed", "task_paused", "task_finished"].includes(taskControlEvent.type)) ||
      (pendingCommand.type === "stop" && taskControlEvent.type === "task_finished")
    )
      setPendingCommand(null);
  }, [pendingCommand, taskControlEvent]);
  const startFirst = async () => {
    if (!enabledTasks.length || hasActiveTask || commandPending) return;
    setPendingCommand({ type: "start", afterRevision: taskControlEvent.revision });
    try {
      const sent = await onCommand(t.startEnabled, {
        type: "start_tasks",
        tasks: enabledTasks.map((task) => task.id),
      });
      if (!sent) setPendingCommand(null);
    } catch {
      setPendingCommand(null);
    }
  };
  return (
    <>
      <div className="section-heading">
        <div>
          <h2>{t.title}</h2>
          <p>{t.hint}</p>
        </div>
        <div className="button-row"><button
          type="button"
          aria-pressed={overlayVisible}
          title={t.overlayToggleHint}
          disabled={commandPending || (settings.overlay?.mode ?? "sidebar") === "off"}
          onClick={() => void bridge.toggleOverlay().then(setOverlayVisible).catch(() => setOverlayVisible(false))}
        >
          {t.overlayToggle}
        </button><button
          className="primary"
          disabled={!enabledTasks.length || hasActiveTask || commandPending}
          onClick={() => void startFirst()}
        >
          {(pendingCommand?.type === "start" || startPending) && !pendingCommand?.taskId ? (language === "zh-CN" ? "启动检查中…" : "Checking before start…") : t.startEnabled}
        </button><button disabled={!hasActiveTask || commandPending} onClick={() => {
          setPendingCommand({type: "stop", afterRevision: taskControlEvent.revision});
          void onCommand(t.stopTask, {type: "stop_task"}).then(sent => { if (!sent) setPendingCommand(null); }, () => setPendingCommand(null));
        }}>{pendingCommand?.type === "stop" ? (language === "zh-CN" ? "停止中…" : "Stopping…") : (language === "zh-CN" ? "停止任务与队列" : "Stop task and queue")}</button></div>
      </div>
      <div className="task-list">
        {tasks.map((task) => {
          const loopKey = task.id === "blackjack"
            ? "blackjack_infinite_loop"
            : task.id === "hunter_rank"
              ? "hunter_rank_infinite_loop"
              : task.id === "hide_seek"
                ? "hide_seek_infinite_loop"
                : "hunter_match_infinite_loop";
          const action: "start" | "pause" | "resume" =
            task.status === "running"
              ? "pause"
              : task.status === "paused"
                ? "resume"
                : "start";
          const label =
            action === "pause"
              ? t.pauseTask
              : action === "resume"
                ? t.resumeTask
                : t.startTask;
          const [name, description] = taskCopy(task, language);
          return (
            <div className="task-block" key={task.id}>
            <article className="task-card" data-enabled={task.enabled}>
              <label className="switch">
                <input
                  type="checkbox"
                  aria-label={language === "zh-CN" ? `启用${name}任务` : `Enable ${name} task`}
                  checked={task.enabled}
                  onChange={(event) =>
                    update(task.id, { enabled: event.target.checked })
                  }
                />
                <span />
              </label>
              <div className="task-copy">
                <h3>{name}</h3>
                <p>{description}</p>
              </div>
              <button
                disabled={commandPending || (action === "start" && hasActiveTask)}
                onClick={() => void (async () => {
                  setPendingCommand({ type: action, afterRevision: taskControlEvent.revision, taskId: task.id });
                  try {
                    const sent = await onCommand(
                      label,
                      action === "pause"
                        ? { type: "pause_task" }
                        : action === "resume"
                          ? { type: "resume_task" }
                          : { type: "start_task", task: task.id },
                    );
                    if (!sent) setPendingCommand(null);
                  } catch {
                    setPendingCommand(null);
                  }
                })()}
              >
                {pendingCommand?.taskId === task.id ? (language === "zh-CN" ? (action === "start" ? "检查中…" : "处理中…") : (action === "start" ? "Checking…" : "Working…")) : action === "pause"
                  ? t.pause
                  : action === "resume"
                    ? t.resume
                    : t.execute}
              </button>
              <button className="task-edit-button" aria-expanded={editingTask === task.id} aria-controls={`editor-${task.id}`} onClick={() => {
                setClosingTask(editingTask);
                setEditingTask(editingTask === task.id ? null : task.id);
              }}>
                {editingTask === task.id ? t.closeEdit : t.edit}
              </button>
              <span key={task.status} className={`tag task-status ${task.status}`}>{statusLabel(task.status, language)}</span>
            </article>
            {(editingTask === task.id || closingTask === task.id) && <div className={`task-editor-reveal${editingTask === task.id ? "" : " is-closing"}`}
              ref={(element) => element?.toggleAttribute("inert", editingTask !== task.id)} aria-hidden={editingTask !== task.id}>
              <div><section id={`editor-${task.id}`} className="task-editor panel">
              <h3>{name} · {t.edit}</h3>
              {task.id === "journal" ? <>
                <label>{labels.journalSec}
                  <NumberInput language={language} min="30" max="3600" step="30" value={settings.journal?.sec ?? defaultJournalRunSettings.sec} onValue={sec => updateJournal({sec})} />
                </label>
                <label>{labels.journalLoop}
                  <NumberInput language={language} min="1" max="10" value={settings.journal?.loop ?? defaultJournalRunSettings.loop} onValue={loop => updateJournal({loop})} />
                </label>
                <div className="task-toggle"><span>{labels.journalLiveSnap}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalLiveSnap} checked={settings.journal?.live_snap ?? false} onChange={event => updateJournal({live_snap: event.target.checked})} />
                    <span />
                  </label>
                </div>
                <p>{labels.journalRunHint}</p>
              </> : task.id === "login_lobby" ? <>
                <label>{labels.loginPlatform}
                  <select value={settings.automation.login_platform} onChange={(event) => updateAutomation({ login_platform: event.target.value as Settings["automation"]["login_platform"] })}>
                    <option value="android">{labels.android}</option>
                    <option value="ios">{labels.ios}</option>
                  </select>
                </label>
                <label>{labels.loginTimeout}
                  <NumberInput language={language} min="30" max="900" value={settings.automation.login_timeout_seconds} onValue={login_timeout_seconds => updateAutomation({login_timeout_seconds})} />
                </label>
                {timingFields.map(([key, label, min, max]) => <label key={key}>{label}
                  <NumberInput language={language} min={min} max={max} value={settings.automation[key]} onValue={value => updateAutomation({[key]: value})} />
                </label>)}
              </> : <>
                <div className="task-toggle"><span>{t.infiniteLoop}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={t.infiniteLoop} checked={settings.automation[loopKey]} onChange={(event) => updateAutomation({ [loopKey]: event.target.checked })} />
                    <span />
                  </label>
                </div>
                {task.id === "blackjack" && <label>{t.cameraScale}
                  <NumberInput language={language} min="20" max="300" value={settings.automation.camera_turn_scale_percent} onValue={camera_turn_scale_percent => updateAutomation({camera_turn_scale_percent})} />
                </label>}
                {timingFields.map(([key, label, min, max]) => <label key={key}>{label}
                  <NumberInput language={language} min={min} max={max} value={settings.automation[key]} onValue={value => updateAutomation({[key]: value})} />
                </label>)}
              </>}
              <p>{t.editHint}</p>
            </section></div></div>}
            </div>
          );
        })}
      </div>
    </>
  );
}
function Runtime({
  language,
  snapshot,
  runtimeEvent,
  onRefresh,
  onCommand,
}: {
  language: Language;
  snapshot: EngineSnapshot;
  runtimeEvent: EngineEvent | null;
  onRefresh: () => Promise<void>;
  onCommand: (label: string, command: Record<string, unknown>) => void;
}) {
  const t = translations[language].runtime;
  const [command, setCommand] = useState('{ "type": "ping" }');
  const [error, setError] = useState<string | null>(null);
  const send = () => {
    try {
      const parsed = JSON.parse(command) as Record<string, unknown>;
      setError(null);
      onCommand(t.sendCommand, parsed);
    } catch {
      setError(t.invalidJson);
    }
  };
  return (
    <div className="runtime-grid">
      <section className="panel">
        <div className="panel-title">
          <div>
            <h2>{t.snapshot}</h2>
            <p>{t.refreshHint}</p>
          </div>
          <button onClick={() => void onRefresh()}>{t.refresh}</button>
        </div>
        <pre className="code-block">{JSON.stringify(snapshot, null, 2)}</pre>
        {runtimeEvent && (
          <>
            <h3 className="event-title">{t.latestEvent}</h3>
            <pre className="code-block">
              {JSON.stringify(runtimeEvent, null, 2)}
            </pre>
          </>
        )}
      </section>
      <section className="panel">
        <div className="panel-title">
          <div>
            <h2>{t.command}</h2>
            <p>{t.commandHint}</p>
          </div>
        </div>
        <textarea
          className="command-input" aria-label={t.command} aria-invalid={!!error} aria-describedby={error ? "command-error" : undefined}
          value={command}
          onChange={(event) => setCommand(event.target.value)}
          spellCheck={false}
        />
        {error && <p id="command-error" className="form-error" role="alert">{error}</p>}
        <button className="primary" onClick={send}>
          {t.send}
        </button>
      </section>
    </div>
  );
}
function Debug({
  language,
  windowInfo,
  frame,
  diagnosticError,
  templateMatch,
  lastPlannedAction,
  developerInputEnabled,
  appendLog,
  setNotice,
}: {
  language: Language;
  windowInfo: WindowInfo | null;
  frame: CaptureFrame | null;
  diagnosticError: EngineEvent | null;
  templateMatch: TemplateTestResult | null;
  lastPlannedAction: EngineEvent | null;
  developerInputEnabled: boolean;
  appendLog: (level: LogLevel, message: string, source?: string) => void;
  setNotice: (value: string, error?: boolean, details?: string) => void;
}) {
  const t = translations[language].debug;
  const [tab, setTab] = useState<"capture" | "dev">("capture");
  const [templateName, setTemplateName] = useState("test/mock_template.pgm");
  const [busy, setBusy] = useState<string | null>(null);
  const request = async (label: string, action: () => Promise<unknown>, waitsForResult = false) => {
    if (busy) return;
    setBusy(label);
    try {
      await action();
      const completed = language === "zh-CN" ? `${label}已完成` : `${label} completed`;
      appendLog("info", waitsForResult ? completed : translations[language].waitingEvent(label), "debug");
      setNotice(waitsForResult ? completed : translations[language].actionNotice(label));
    } catch (error) {
      const message = translations[language].actionFailed(
        label,
        asMessage(error),
      );
      appendLog("error", message, "debug");
      setNotice(language === "zh-CN" ? "操作未完成" : "Action failed", true, asMessage(error));
    } finally {
      setBusy(null);
    }
  };
  const sendInput = async (label: string, action: Record<string, unknown>) =>
    request(label, async () => {
      if (!developerInputEnabled)
        await bridge.inputTest({ type: "set_enabled", enabled: true });
      await bridge.inputTest(action);
    });
  const dash = "—";
  const matchReasons = windowInfo?.match_reasons?.map(
    (reason) =>
      t.matchReasonLabels[
        reason as keyof typeof t.matchReasonLabels
      ] ?? reason,
  );
  return (
    <div className="debug-page">
      {diagnosticError && (
        <section className="diagnostic-error" role="alert">
          <strong>{t.errorTitle}</strong>
          <span>{messageLanguage(diagnosticError.message ?? diagnosticError.code ?? "", language)}</span>
          {diagnosticError.request_id && (
            <small>
              {t.requestId}: {diagnosticError.request_id}
            </small>
          )}
        </section>
      )}
      <div className="debug-tabs" role="tablist" aria-label={language === "zh-CN" ? "诊断视图" : "Diagnostics views"}>
        <button type="button" role="tab" aria-selected={tab === "capture"} className={`debug-tab${tab === "capture" ? " is-active" : ""}`} onClick={() => setTab("capture")}>{language === "zh-CN" ? "捕捉诊断" : "Capture"}</button>
        <button type="button" role="tab" aria-selected={tab === "dev"} className={`debug-tab${tab === "dev" ? " is-active" : ""}`} onClick={() => setTab("dev")}>{language === "zh-CN" ? "开发工具" : "Developer tools"}</button>
      </div>
      {tab === "capture" && <>
      <div className="debug-toolbar">
        <p className={`debug-status${windowInfo?.found ? " is-found" : ""}`}>
          <i className="debug-dot" aria-hidden="true" />
          {windowInfo ? <>
            <b>{windowInfo.found ? t.found : t.notFound}</b>
            <span className="debug-sep">/</span>{windowInfo.title || dash}
            <span className="debug-sep">/</span>{[windowInfo.process_name, windowInfo.process_id && `#${windowInfo.process_id}`].filter(Boolean).join(" ") || dash}
            <span className="debug-sep">/</span>{windowInfo.client_rect ? `${windowInfo.client_rect.width ?? "?"} × ${windowInfo.client_rect.height ?? "?"}` : dash}
          </> : <b>{language === "zh-CN" ? "尚未检测窗口" : "No window detected"}</b>}
        </p>
        <div className="debug-actions">
          <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => void request(t.detectWindow, bridge.detectWindow, true)}>{busy === t.detectWindow ? (language === "zh-CN" ? "检查中…" : "Checking…") : t.detect}</button>
          <button type="button" className="primary" disabled={Boolean(busy)} onClick={() => void request(t.captureFrame, bridge.captureFrame, true)}>{busy === t.captureFrame ? (language === "zh-CN" ? "捕获中…" : "Capturing…") : t.capture}</button>
        </div>
      </div>
      <section className="debug-card">
        <div className="debug-card-head">
          <h2>{t.preview}</h2>
          <span>{frame ? <>{language === "zh-CN" ? "最近一帧" : "Latest frame"} <b>{frame.captured_at ?? dash}</b></> : (language === "zh-CN" ? "尚未捕获" : "No frame yet")}</span>
        </div>
        <div className="debug-card-body">
          <div className={`debug-stage${frame?.imageUrl ? " has-frame" : ""}`}>
            {frame?.imageUrl ? <img src={frame.imageUrl} alt={t.captureAlt} />
              : frame ? <span>{frame.width} × {frame.height}<small>{frame.source ?? "unknown"} · {frame.path}</small></span>
              : <span className="debug-empty"><b>{t.noFrame}</b><small>{language === "zh-CN" ? "捕获后在这里显示 16:9 游戏画面" : "The captured 16:9 frame appears here"}</small></span>}
          </div>
          <aside className="debug-facts">
            <dl><dt>{t.resolution}</dt><dd>{frame ? `${frame.width ?? "?"} × ${frame.height ?? "?"}` : dash}</dd></dl>
            <dl><dt>{t.duration}</dt><dd>{frame?.capture_ms == null ? dash : `${frame.capture_ms.toFixed(1)} ms`}</dd></dl>
            <dl><dt>{t.fileSize}</dt><dd>{frame?.file_size == null ? dash : `${(frame.file_size / 1024).toFixed(1)} KiB`}</dd></dl>
            <dl><dt>{t.captureBackend}</dt><dd>{frame?.source ?? dash}</dd></dl>
            <div className="debug-path">
              <span>{t.filePath}</span>
              <code>{frame?.path ?? dash}</code>
              <div className="debug-path-actions">
                <button type="button" disabled={!frame?.path} onClick={() => { void bridge.openScreenshotsDirectory().catch(() => undefined); }}>{language === "zh-CN" ? "打开目录" : "Open folder"}</button>
                <button type="button" disabled={!frame?.path} onClick={() => { if (frame?.path) void navigator.clipboard?.writeText(frame.path).then(() => setNotice(language === "zh-CN" ? "路径已复制" : "Path copied")).catch(() => undefined); }}>{language === "zh-CN" ? "复制路径" : "Copy path"}</button>
              </div>
            </div>
          </aside>
        </div>
      </section>
      {windowInfo && <details className="debug-drawer">
        <summary>
          <span className="debug-drawer-title">{t.gameWindow}</span>
          <span className="debug-drawer-summary">{windowInfo ? [windowInfo.title || dash, [windowInfo.process_name, windowInfo.process_id && `#${windowInfo.process_id}`].filter(Boolean).join(" "), windowInfo.is_foreground == null ? "" : windowInfo.is_foreground ? t.foreground : t.background, windowInfo.client_rect ? `${windowInfo.client_rect.width ?? "?"} × ${windowInfo.client_rect.height ?? "?"}` : ""].filter(Boolean).join(" · ") : (language === "zh-CN" ? "尚未检测" : "Not detected yet")}</span>
          <i className="debug-drawer-caret" aria-hidden="true" />
        </summary>
        {windowInfo && <dl className="debug-spec">
          <div><dt>{t.title}</dt><dd>{windowInfo.title || dash}</dd></div>
          <div><dt>{t.process}</dt><dd>{[windowInfo.process_name, windowInfo.process_id && `#${windowInfo.process_id}`].filter(Boolean).join(" ") || dash}</dd></div>
          <div><dt>{t.className}</dt><dd>{windowInfo.class_name || dash}</dd></div>
          <div><dt>{t.clientRect}</dt><dd>{windowInfo.client_rect ? `(${windowInfo.client_rect.left ?? "?"}, ${windowInfo.client_rect.top ?? "?"}) · ${windowInfo.client_rect.width ?? "?"} × ${windowInfo.client_rect.height ?? "?"}` : dash}</dd></div>
          <div><dt>{t.dpi}</dt><dd>{windowInfo.dpi_scale == null ? dash : `${windowInfo.dpi_scale}×`}</dd></div>
          <div><dt>{t.windowState}</dt><dd>{windowInfo.is_foreground == null && windowInfo.is_minimized == null ? dash : `${windowInfo.is_foreground ? t.foreground : t.background} · ${windowInfo.is_minimized ? t.minimized : t.restored}`}</dd></div>
          <div><dt>{t.responding}</dt><dd>{windowInfo.is_responding == null ? dash : windowInfo.is_responding ? t.responsive : t.unresponsive}</dd></div>
          <div><dt>{t.matchReasons}</dt><dd>{matchReasons?.length ? matchReasons.join(language === "zh-CN" ? "、" : ", ") : dash}</dd></div>
          <div><dt>{t.captureBackend}</dt><dd>{windowInfo.capture_backend ?? dash}</dd></div>
          <div><dt>{t.configuredBackend}</dt><dd>{windowInfo.capture_backend_configured ?? dash}</dd></div>
          <div><dt>{t.captureNote}</dt><dd>{windowInfo.capture_last_error ?? dash}</dd></div>
          <div><dt>{t.requestId}</dt><dd>{windowInfo.request_id ?? dash}</dd></div>
        </dl>}
      </details>}
      </>}
      {tab === "dev" && <section className="debug-card debug-dev">
        <div className="debug-dev-cols">
          <div className="debug-dev-col">
            <h3>{t.template}</h3>
            <p>{t.templateHint}</p>
            <div className="debug-dev-field">
              <input value={templateName} onChange={(event) => setTemplateName(event.target.value)} placeholder={t.templatePlaceholder} aria-label={t.templatePath} />
              <button type="button" className="primary" disabled={Boolean(busy) || !templateName.trim()} onClick={() => void request(t.testTemplateRequest, () => bridge.testTemplate(templateName.trim()))}>{t.testTemplate}</button>
            </div>
            {templateMatch && <div className="debug-dev-result">
              <span>{t.result}</span>
              <b>{templateMatch.found ? t.matched : t.unmatched}</b>
              <span>{t.confidence} {templateMatch.confidence?.toFixed(3) ?? dash}</span>
              <code>{templateMatch.template ?? dash}</code>
            </div>}
          </div>
          <div className="debug-dev-col">
            <h3>{t.input}</h3>
            <p>{t.inputHint}{developerInputEnabled ? t.enabled : t.disabled}。</p>
            <div className="debug-dev-buttons">
              <button type="button" disabled={Boolean(busy)} onClick={() => void sendInput(t.clickTest, { type: "click", x: 100, y: 100 })}>{t.testClick}</button>
              <button type="button" disabled={Boolean(busy)} onClick={() => void sendInput(t.keyTest, { type: "press", key: "esc" })}>{t.testEsc}</button>
            </div>
            {lastPlannedAction && <div className="debug-dev-result">
              <span>{t.lastAction}</span>
              <code>{lastPlannedAction.action ?? dash}</code>
            </div>}
          </div>
        </div>
      </section>}
    </div>
  );
}
const Logs = memo(function Logs({
  language,
  entries,
  verbose,
  onClear,
}: {
  language: Language;
  entries: LogEntry[];
  verbose: boolean;
  onClear: () => void;
}) {
  const t = translations[language].logs;
  const [level, setLevel] = useState<"all" | LogLevel>("all");
  const [query, setQuery] = useState("");
  const deferredQuery = useDeferredValue(query);
  const [page, setPage] = useState(1);
  const [jump, setJump] = useState("");
  const shown = useMemo(
    () => filterLogs(entries, level, deferredQuery, verbose),
    [entries, level, deferredQuery, verbose],
  );
  const pageCount = Math.max(1, Math.min(99, Math.ceil(shown.length / 1000)));
  const currentPage = Math.min(page, pageCount);
  const visible = shown.slice((currentPage - 1) * 1000, currentPage * 1000);
  const pages = [...new Set([1, currentPage - 1, currentPage, currentPage + 1, pageCount])]
    .filter((value) => value >= 1 && value <= pageCount).sort((a, b) => a - b);
  return (
    <section className="panel logs-panel">
      <div className="log-toolbar">
        <div className="filters">
          <select
            aria-label={t.level}
            value={level}
            onChange={(event) => {
              setLevel(event.target.value as "all" | LogLevel);
              setPage(1);
            }}
          >
            <option value="all">{t.all}</option>
            {(["debug", "info", "warning", "error"] as const).map((item) => (
              <option key={item} value={item}>
                {translations[language].levels[item]}
              </option>
            ))}
          </select>
          <input
            aria-label={t.filter}
            placeholder={t.filter}
            value={query}
            onChange={(event) => { setQuery(event.target.value); setPage(1); }}
          />
        </div>
        <button onClick={() => { onClear(); setPage(1); }}>{t.clear}</button>
      </div>
      <div className="log-table">
        <div className="log-head">
          <span>{t.time}</span>
          <span>{t.level}</span>
          <span>{t.source}</span>
          <span>{t.message}</span>
        </div>
        {visible.length ? (
          visible.map((entry) => (
            <div className="log-row" key={entry.id}>
              <time>{entry.at}</time>
              <span>
                <b className={`level ${entry.level}`}>
                  {translations[language].levels[entry.level]}
                </b>
              </span>
              <span>{entry.source}</span>
              <span>{messageLanguage(entry.message, language)}{verbose && entry.details && <details className="log-details"><summary>{language === "zh-CN" ? "详细记录" : "Full record"}</summary><pre>{JSON.stringify(entry.details, null, 2)}</pre></details>}</span>
            </div>
          ))
        ) : (
          <p className="empty">{t.empty}</p>
        )}
      </div>
      <div className="log-pagination">
        <span>{shown.length} {t.total}</span>
        <button disabled={currentPage === 1} onClick={() => setPage(currentPage - 1)}>{t.previous}</button>
        {pages.map((value, index) => (
          <span key={value}>
            {index > 0 && value - pages[index - 1] > 1 && <span className="page-gap">…</span>}
            <button className={value === currentPage ? "active" : ""} onClick={() => setPage(value)}>{value}</button>
          </span>
        ))}
        <button disabled={currentPage === pageCount} onClick={() => setPage(currentPage + 1)}>{t.next}</button>
        {pageCount > 5 && <form onSubmit={(event) => {
          event.preventDefault();
          const target = Number(jump);
          if (Number.isInteger(target) && target >= 1 && target <= pageCount) setPage(target);
          setJump("");
        }}><input aria-label={t.page} type="number" min="1" max={pageCount} value={jump} onChange={(event) => setJump(event.target.value)} /><button type="submit">{t.jump}</button></form>}
      </div>
    </section>
  );
});
type OverlayStateCopy = {
  overlayStateVisible: string;
  overlayStateVisibleManual: string;
  overlayStateHiddenTaskInactive: string;
  overlayStateHiddenManualOff: string;
  overlayStateHiddenModeOff: string;
  overlayStateHiddenUnavailable: string;
  overlayStateUnknown: string;
};

/** Maps the Rust `overlay_state` event to the bilingual status line. */
export function overlayStateText(
  state: OverlayRuntimeState | null | undefined,
  mode: Settings["overlay"]["mode"] | undefined,
  t: OverlayStateCopy,
): string {
  if (state?.visible) {
    return state.reason === "manual_on" ? t.overlayStateVisibleManual : t.overlayStateVisible;
  }
  if (!state) return mode === "off" ? t.overlayStateHiddenModeOff : t.overlayStateUnknown;
  switch (state.reason) {
    case "mode_off": return t.overlayStateHiddenModeOff;
    case "manual_off": return t.overlayStateHiddenManualOff;
    case "manual_on":
    case "task_active": return t.overlayStateHiddenUnavailable;
    case "task_inactive": return t.overlayStateHiddenTaskInactive;
    default: return t.overlayStateUnknown;
  }
}
export function SettingsPage({
  language,
  settings,
  setSettings,
  support,
  onNotice,
  overlayState,
}: {
  language: Language;
  settings: Settings;
  setSettings: (value: Settings) => void;
  support: ReactNode;
  onNotice: (message: string, error?: boolean, details?: string) => void;
  overlayState?: OverlayRuntimeState | null;
}) {
  const t = translations[language].settings;
  const [settingsActionBusy, setSettingsActionBusy] = useState(false);
  const desktopAction = async (action: () => Promise<unknown>) => {
    if (settingsActionBusy) return;
    setSettingsActionBusy(true);
    try { await action(); } catch (error) { onNotice(language === "zh-CN" ? "操作未完成" : "Action failed", true, asMessage(error)); }
    finally { setSettingsActionBusy(false); }
  };
  const updateApp = (patch: Partial<Settings["app"]>) =>
    setSettings({ ...settings, app: { ...settings.app, ...patch } });
  const updateEngine = (patch: Partial<Settings["engine"]>) =>
    setSettings({ ...settings, engine: { ...settings.engine, ...patch } });
  const updateWindow = (patch: Partial<Settings["game_window"]>) =>
    setSettings({
      ...settings,
      game_window: { ...settings.game_window, ...patch },
    });
  const updateCapture = (patch: Partial<Settings["capture"]>) =>
    setSettings({ ...settings, capture: { ...settings.capture, ...patch } });
  const updateVision = (patch: Partial<Settings["vision"]>) =>
    setSettings({ ...settings, vision: { ...settings.vision, ...patch } });
  const updateOverlay = (patch: Partial<Settings["overlay"]>) =>
    setSettings({
      ...settings,
      overlay: { ...defaults.overlay, ...settings.overlay, ...patch },
    });
  const updateHotkeys = (patch: Partial<Settings["hotkeys"]>) =>
    setSettings({
      ...settings,
      hotkeys: { ...DEFAULT_HOTKEYS, ...settings.hotkeys, ...patch },
    });
  const overlayHotkeyWarning = overlayHotkeyConflict(settings.hotkeys);
  return (
    <section className="settings-form">
      <section className="panel">
        <h2>{t.general}</h2>
        <p>{t.generalHint}</p>
        <SettingGroup>
        <SettingRow icon="theme" title={t.theme} description={language === "zh-CN" ? "设置助手界面的外观" : "Choose the appearance of the assistant."} language={language}>
          <select
            value={settings.app.theme}
            onChange={(event) =>
              updateApp({
                theme: event.target.value as Settings["app"]["theme"],
              })
            }
          >
            <option value="system">{t.system}</option>
            <option value="light">{t.light}</option>
            <option value="dark">{t.dark}</option>
          </select>
        </SettingRow>
        <SettingRow icon="language" title={t.language} description={language === "zh-CN" ? "设置程序界面使用的语言" : "Choose the interface language."} language={language}>
          <select
            value={settings.app.language}
            onChange={(event) =>
              updateApp({ language: event.target.value as Language })
            }
          >
            <option value="zh-CN">简体中文</option>
            <option value="en-US">English</option>
          </select>
        </SettingRow>
        <SettingRow icon="power" title={language === "zh-CN" ? "开机启动助手" : "Launch at sign-in"} description={language === "zh-CN" ? "登录 Windows 后自动启动助手" : "Start the assistant when you sign in to Windows."} language={language}>
          <input type="checkbox" role="switch" checked={settings.app.launch_on_login} onChange={(event) => updateApp({ launch_on_login: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="scale" title={language === "zh-CN" ? "界面缩放" : "Interface scale"} description={language === "zh-CN" ? "调整文字与控件的显示大小" : "Adjust the size of text and controls."} language={language}>
          <select value={settings.app.ui_scale_percent} onChange={(event) => updateApp({ ui_scale_percent: Number(event.target.value) })}>{[75, 90, 100, 110, 125, 150].map((scale) => <option key={scale} value={scale}>{scale}%</option>)}</select>
        </SettingRow>
        <SettingRow icon="window" title={language === "zh-CN" ? "恢复窗口默认大小" : "Restore default window size"} description={language === "zh-CN" ? "恢复助手窗口为 1280 × 840，不改变界面缩放" : "Restore the assistant to 1280 × 840 without changing interface scale."} language={language}>
          <button disabled={settingsActionBusy || !isTauri()} onClick={() => void desktopAction(bridge.resetWindowSize)}>{language === "zh-CN" ? "恢复默认" : "Restore default"}</button>
        </SettingRow>
        <SettingRow icon="keyboard" title={language === "zh-CN" ? "启动 / 停止引擎快捷键" : "Start / stop engine shortcut"} description={language === "zh-CN" ? "在任何窗口中使用此快捷键切换引擎状态" : "Toggle the engine from any window."} language={language}>
          <select value={settings.app.engine_hotkey} onChange={(event) => updateApp({ engine_hotkey: event.target.value })}>{Array.from({ length: 12 }, (_, index) => `F${index + 1}`).map((key) => <option key={key} disabled={key === settings.app.recognition_hotkey || key === settings.app.floor_hotkey}>{key}</option>)}</select>
        </SettingRow>
        </SettingGroup>
        <SettingGroup>
        <h3 className="setting-group-title">{t.globalHotkeys}</h3>
        <p className="setting-group-hint">{t.globalHotkeysHint}</p>
        <SettingRow icon="keyboard" title={language === "zh-CN" ? "地图识别快捷键" : "Map recognition shortcut"} description={language === "zh-CN" ? "仅在游戏前台响应，保留原按键，不切走游戏焦点。先在手记中选择赛季、难度与显示方式。" : "Works only while the game is foreground; preserves game input and focus. Select the season, difficulty and display in Journal first."} language={language}>
          <select value={settings.app.recognition_hotkey} onChange={event => updateApp({ recognition_hotkey: event.target.value })}>{[..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", ...Array.from({ length: 12 }, (_, index) => `F${index + 1}`)].map(key => <option key={key} disabled={key === settings.app.engine_hotkey || key === settings.app.floor_hotkey}>{key}</option>)}</select>
        </SettingRow>
        <SettingRow icon="keyboard" title={language === "zh-CN" ? "楼层切换快捷键" : "Floor switching shortcut"} description={language === "zh-CN" ? "进入地图的全窗口预览后，在游戏或助手前台切换显示楼层，不操作游戏。" : "Cycle displayed floors in the full-window map preview while the game or assistant is foreground. Does not control the game."} language={language}>
          <select value={settings.app.floor_hotkey} onChange={event => updateApp({ floor_hotkey: event.target.value })}>{[..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", ...Array.from({ length: 12 }, (_, index) => `F${index + 1}`)].map(key => <option key={key} disabled={key === settings.app.engine_hotkey || key === settings.app.recognition_hotkey}>{key}</option>)}</select>
        </SettingRow>
        <SettingRow icon="keyboard" title={t.hotkeyStartLabel} description={t.hotkeyStartHint} language={language}>
          <input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.start} value={settings.hotkeys?.start ?? DEFAULT_HOTKEYS.start} onChange={(event) => updateHotkeys({ start: event.target.value })} />
        </SettingRow>
        <SettingRow icon="keyboard" title={t.hotkeyStopLabel} description={t.hotkeyStopHint} language={language}>
          <input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.stop} value={settings.hotkeys?.stop ?? DEFAULT_HOTKEYS.stop} onChange={(event) => updateHotkeys({ stop: event.target.value })} />
        </SettingRow>
        <SettingRow
          icon="window"
          title={t.hotkeyOverlayLabel}
          description={<>{t.hotkeyOverlayHint}{overlayHotkeyWarning && <span className="setting-inline-note" role="alert">{t.hotkeyConflictWarning}</span>}</>}
          language={language}
        >
          <input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.overlay_toggle} value={settings.hotkeys?.overlay_toggle ?? DEFAULT_HOTKEYS.overlay_toggle} onChange={(event) => updateHotkeys({ overlay_toggle: event.target.value })} />
        </SettingRow>
        <SettingRow icon="play" title={t.launch} description={language === "zh-CN" ? "打开助手时自动启动自动化引擎" : "Start the automation engine when the assistant opens."} language={language}>
          <input
            type="checkbox" role="switch"
            checked={settings.app.launch_engine_on_start}
            onChange={(event) =>
              updateApp({ launch_engine_on_start: event.target.checked })
            }
          />
        </SettingRow>
        <SettingRow icon="moon" title={t.preventSystemSleep} description={language === "zh-CN" ? "助手打开期间阻止系统自动休眠" : "Prevent automatic system sleep while the assistant is open."} language={language}>
          <input
            type="checkbox" role="switch"
            checked={settings.app.prevent_system_sleep}
            onChange={(event) =>
              updateApp({ prevent_system_sleep: event.target.checked })
            }
          />
        </SettingRow>
        <SettingRow icon="monitor" title={t.preventDisplaySleep} description={language === "zh-CN" ? "助手打开期间保持屏幕亮起，阻止空闲自动锁屏" : "Keep the display awake and prevent idle locking while open."} language={language}>
          <input
            type="checkbox" role="switch"
            checked={settings.app.prevent_display_sleep}
            onChange={(event) =>
              updateApp({ prevent_display_sleep: event.target.checked })
            }
          />
        </SettingRow>
        <SettingRow icon="journal" title={t.overlayModeLabel} description={<>{t.overlayModeHint}<span className="setting-inline-note">{t.overlayStateLabel}：{overlayStateText(overlayState, settings.overlay?.mode ?? "sidebar", t)}<br />{t.overlayManualPreviewHint}</span></>} language={language}>
          <select
            value={settings.overlay?.mode ?? "sidebar"}
            onChange={(event) => {
              const mode = event.target.value as Settings["overlay"]["mode"];
              updateOverlay({ mode });
              void bridge.setOverlayMode(mode).catch(error =>
                onNotice(language === "zh-CN" ? "实时日志依附设置失败" : "Live log overlay setting failed", true, asMessage(error)));
            }}
          >
            <option value="off">{t.overlayOff}</option>
            <option value="sidebar">{t.overlaySidebar}</option>
            <option value="corner">{t.overlayCorner}</option>
          </select>
        </SettingRow>
        <SettingRow icon="window" title={t.overlayInteractive} description={t.overlayInteractiveHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.overlay?.interactive ?? false}
            onChange={(event) => updateOverlay({ interactive: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="code" title={t.developerMode} description={t.developerModeHint} language={language}>
          <input
            type="checkbox" role="switch"
            checked={settings.app.developer_mode}
            onChange={(event) =>
              updateApp({ developer_mode: event.target.checked })
            }
          />
        </SettingRow>
        </SettingGroup>
      </section>
      <details className="advanced-settings"><summary>{language === "zh-CN" ? "高级设置 · 游戏窗口 / 捕捉 / 识别诊断" : "Advanced · window / capture / diagnostics"}</summary>
      <section className="panel developer-panel">
        <h2>{t.gameWindow}</h2>
        <p>{t.gameWindowHint}</p>
        <SettingGroup>
        <SettingRow icon="resolution" title={t.windowResolution} description={language === "zh-CN" ? "开启引擎时应用；单独启动游戏不应用" : "Apply when the engine is enabled, not when launching the game alone."} language={language}>
          <select value={settings.game_window.resolution} onChange={(event) => updateWindow({ resolution: event.target.value as Settings["game_window"]["resolution"] })}>
            {["2560x1440", "1920x1080", "1600x900", "1280x720"].map((value) => <option key={value} value={value}>{value.replace("x", " × ")}</option>)}
          </select>
        </SettingRow>
        <SettingRow icon="position" title={t.windowPosition} description={language === "zh-CN" ? "开启引擎时应用；单独启动游戏不改变位置" : "Apply when the engine is enabled; game launch alone preserves placement."} language={language}>
          <select value={settings.game_window.position} onChange={(event) => updateWindow({ position: event.target.value as Settings["game_window"]["position"] })}>
            {Object.entries(t.windowPositions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </SettingRow>
        <SettingRow icon="window" title={t.borderlessLayout} description={t.borderlessLayoutHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.game_window.borderless_layout}
            onChange={(event) => updateWindow({ borderless_layout: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="window" title={t.alwaysOnTop} description={t.alwaysOnTopHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.game_window.always_on_top}
            onChange={(event) => updateWindow({ always_on_top: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="play" title={t.focusGameOnStart} description={t.focusGameOnStartHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.game_window.focus_game_on_start}
            onChange={(event) => updateWindow({ focus_game_on_start: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="position" title={t.refocusGameWhenRunning} description={t.refocusGameWhenRunningHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.game_window.refocus_game_when_running ?? true}
            onChange={(event) => updateWindow({ refocus_game_when_running: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="window" title={t.overlayAlwaysOnTop} description={t.overlayAlwaysOnTopHint} language={language}>
          <input type="checkbox" role="switch"
            checked={settings.overlay?.always_on_top ?? true}
            onChange={(event) => updateOverlay({ always_on_top: event.target.checked })} />
        </SettingRow>
        <SettingRow icon="search" title={t.titleKeywords} description={language === "zh-CN" ? "用于查找游戏窗口，多个关键词用逗号分隔" : "Find the game window using comma-separated title keywords."} language={language}>
          <KeywordsInput
            value={settings.game_window.title_contains}
            onValue={title_contains => updateWindow({title_contains})}
            placeholder="第五人格，Identity V"
          />
        </SettingRow>
        <SettingRow icon="process" title={t.processNames} description={language === "zh-CN" ? "用于识别游戏进程，多个名称用逗号分隔" : "Identify game processes using comma-separated names."} language={language}>
          <KeywordsInput
            value={settings.game_window.process_names}
            onValue={process_names => updateWindow({process_names})}
            placeholder="dwrg.exe，IdentityV.exe"
          />
        </SettingRow>
        <SettingRow icon="classes" title={t.classNames} description={language === "zh-CN" ? "可选窗口类名；留空使用默认识别" : "Optional window classes. Leave empty for default detection."} language={language}>
          <KeywordsInput value={settings.game_window.class_names} onValue={class_names => updateWindow({class_names})} />
        </SettingRow>
        </SettingGroup>
      </section>
      <section className="panel developer-panel">
        <h2>{t.engineCapture}</h2>
        <p>{t.engineCaptureHint}</p>
        <SettingGroup>
        <SettingRow icon="clock" title={t.heartbeat} description={language === "zh-CN" ? "检测自动化引擎连接状态的时间间隔" : "Interval between engine connection checks."} language={language}>
          <NumberInput language={language}
            min="0.5"
            step="0.5"
            value={settings.engine.heartbeat_interval_seconds}
            onValue={heartbeat_interval_seconds => updateEngine({heartbeat_interval_seconds})}
          />
        </SettingRow>
        <SettingRow icon="camera" title={t.captureBackend} description={language === "zh-CN" ? "选择游戏画面的截图方式" : "Choose how game frames are captured."} language={language}>
          <select
            value={settings.capture.backend}
            onChange={(event) => updateCapture({ backend: event.target.value })}
          >
            <option value="auto">{t.auto}</option>
            <option value="wgc">{t.windowCapture}</option>
            <option value="dxcam">DXcam</option>
            <option value="mss">MSS</option>
          </select>
        </SettingRow>
        <SettingRow icon="memory" title={t.memoryProtection} description={language === "zh-CN" ? "自动检测电脑总内存占用，超过 90% 时清理未使用缓存，可能略微影响脚本速度" : "Monitor total system memory; above 90%, release unused caches. This may briefly slow automation."} language={language}>
          <input
            type="checkbox" role="switch"
            checked={settings.engine.memory_protection}
            onChange={(event) =>
              updateEngine({ memory_protection: event.target.checked })
            }
          />
        </SettingRow>
        </SettingGroup>
      </section>
      <section className="panel developer-panel">
        <h2>{t.recognition}</h2>
        <SettingGroup>
        <SettingRow icon="screenshots" title={language === "zh-CN" ? "任务失败时保存游戏画面" : "Save game frames on task failure"} description={language === "zh-CN" ? "默认开启，仅保存 WGC 游戏窗口画面，最多 20 张、共 100 MiB。可能包含昵称或聊天，也可能早于失败；其他捕捉后端不自动留图。导出需另行选择。" : "On by default for WGC game-window frames, up to 20 images / 100 MiB. May include names or chat and predate the failure. Other backends do not save automatic images; export requires separate selection."} language={language}>
          <input type="checkbox" checked={settings.debug.save_failure_screenshots} onChange={event => setSettings({...settings, debug: {...settings.debug, save_failure_screenshots: event.target.checked}})} />
        </SettingRow>
        <SettingRow icon="logFolder" title={language === "zh-CN" ? "日志文件" : "Log files"} description={language === "zh-CN" ? "完整运行日志保留 7 天，可打开目录查看" : "Full runtime logs are retained for 7 days. Open the folder to inspect them."} language={language}><button disabled={settingsActionBusy} onClick={() => void desktopAction(() => bridge.openLogsDirectory())}>{language === "zh-CN" ? "打开日志目录" : "Open logs folder"}</button></SettingRow>
        <SettingRow icon="screenshots" title={language === "zh-CN" ? "截图文件" : "Screenshot files"} description={language === "zh-CN" ? "识图、调试和失败截图保留 3 天；导出诊断包时可选择追加历史会话。" : "Recognition, debug and failure images are retained for 3 days. Historical sessions can be selected when exporting diagnostics."} language={language}><button disabled={settingsActionBusy} onClick={() => void desktopAction(() => bridge.openScreenshotsDirectory())}>{language === "zh-CN" ? "打开截图目录" : "Open screenshots folder"}</button></SettingRow>
        <SettingRow icon="threshold" title={t.threshold} description={language === "zh-CN" ? "仅用于开发者模板诊断，不影响任务内的识别规则" : "Used for template diagnostics only; task recognition rules are unchanged."} language={language}>
          <NumberInput language={language}
            min="0"
            max="1"
            step="0.01"
            value={settings.vision.template_threshold}
            onValue={template_threshold => updateVision({template_threshold})}
          />
        </SettingRow>
        </SettingGroup>
        {support}
      </section>
      </details>
      <About language={language} />
    </section>
  );
}
function About({ language }: { language: Language }) {
  const t = translations[language].about;
  const [linkError, setLinkError] = useState("");
  return (
    <section className="panel about settings-about">
      <div className="about-intro">
        <img className="large-mark" src={appIcon} alt="" />
        <span className="eyebrow">IDENTITYV ASSISTANT</span>
        <h2>{t.name}</h2>
        <p>{t.description}</p>
      </div>
      <div className="about-details">
        <div>
          <span>{t.version}</span>
          <strong>{appVersion}</strong>
        </div>
        <div>
          <span>{t.author}</span>
          <strong>WaltomAdaam2</strong>
        </div>
        <div>
          <span>{t.license}</span>
          <strong>{language === "zh-CN" ? "GNU GPL v3.0 only" : "GNU GPL v3.0 only"}</strong>
        </div>
        <div>
          <span>{t.stack}</span>
          <strong>React · TypeScript · Tauri</strong>
        </div>
      </div>
      <div className="about-links">
        <a
          className="repository-link"
          href="https://github.com/WaltomAdaam2/IdentityV-Assistant"
          target="_blank"
          rel="noreferrer"
          onClick={(event) => {
            if (!isTauri()) return;
            event.preventDefault();
            setLinkError("");
            void bridge.openRepository().catch((error) => setLinkError(String(error)));
          }}
        >
          GitHub · WaltomAdaam2/IdentityV-Assistant{" "}
          <span aria-hidden="true">↗</span>
        </a>
        <a className="repository-link" href={feedbackGroupUrl} target="_blank" rel="noreferrer"
          onClick={event => {
            if (!isTauri()) return;
            event.preventDefault();
            setLinkError("");
            void bridge.openReleaseLink(feedbackGroupUrl).catch(error => setLinkError(String(error)));
          }}>
          {language === "zh-CN" ? "QQ 反馈群" : "QQ feedback group"} · {feedbackGroup} <span aria-hidden="true">↗</span>
        </a>
      </div>
      {linkError && <p className="form-error" role="alert">{language === "zh-CN" ? "无法打开浏览器：" : "Could not open browser: "}{linkError}</p>}
    </section>
  );
}
