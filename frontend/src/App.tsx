import { messageLanguage } from "./messageLanguage";
import { DEFAULT_HOTKEYS, hotkeyCommand, overlayHotkeyConflict } from "./hotkeys";
import { memo, useCallback, useDeferredValue, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { isTauri } from "@tauri-apps/api/core";
import { version as appVersion } from "../package.json";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { bridge, type LoginAccountList } from "./bridge";
import JournalPage from "./JournalPage";
import ChildSessionPage, { DEFAULT_CHILD_SESSION_SETTINGS } from "./ChildSessionPage";
import OverlayView, { isOverlayWindow } from "./OverlayView";
import UpdatePanel from "./UpdatePanel";
import GameLauncher from "./GameLauncher";
import SupportPanel from "./SupportPanel";
import { useDialog } from "./useDialog";
import { useJournalRecognition } from "./useJournalRecognition";
import { NumberInput, KeywordsInput } from "./SettingsInput";
import SettingRow, { CollapsibleSettingGroup } from "./SettingRow";
import Icon, { type IconName } from "./Icon";
import { Button } from "./components/ui/button";
import { Input } from "./components/ui/input";
import { SettingSelect } from "./components/ui/select";
import { Switch } from "./components/ui/switch";
import {
  defaultJournalRunSettings,
  defaultJournalSettings,
  formatRunKey,
  JOURNAL_DIFFICULTIES,
  JOURNAL_LOADOUT_ITEMS,
  JOURNAL_MAPS,
  JOURNAL_ROLES,
  keyEventToRunKey,
  mouseButtonToRunKey,
  normalizeJournalDifficulty,
  normalizeJournalMap,
  normalizeJournalRole,
  normalizeRunKey,
  type JournalRunSettings,
  type JournalSettings,
} from "./journalData";
import { appendLogBatch, appendNormalLogBatch, filterLogs, isWindowDiagnostic, logDetails, progressLog, type LogEntry, type LogLevel } from "./logs";
import type {
  CaptureFrame,
  EngineEvent,
  EngineSnapshot,
  JournalRunConfig,
  JournalTaskProgress,
  OverlayRuntimeState,
  RuntimeSessionInfo,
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
  | "child_session"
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
      child_session: "桌面分身",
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
      battle_claim: ["一键领取三局对局奖励", "前往推理之径对战统计一键领取今日完成三局后的战斗奖励"],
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
        platform_choice: "选择登录平台", login_landing: "等待登录", account_login: "账号登录页", announcement: "处理公告", activity_popup: "处理活动弹窗", home_lobby: "已到大厅",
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
      borderlessLayoutHint: "默认保留游戏原窗口样式，仅调整客户区尺寸与位置；开启后任务运行期间剥边框并置顶。普通桌面独立启动游戏遵循此开关；桌面分身内为稳定固定无边框 1920×1080。",
      alwaysOnTop: "游戏窗口置顶",
      alwaysOnTopHint: "任务运行期间把游戏窗口保持在其他窗口之上；关闭后不再强制置顶，仍会调整客户区尺寸与位置。",
      focusGameOnStart: "启动任务前聚焦游戏窗口",
      focusGameOnStartHint: "开始任务前由助手把游戏窗口切到前台，避免引擎因 Windows 前台锁无法发送输入；关闭后不主动切换焦点。",
      refocusGameWhenRunning: "运行中失焦自动拉回",
      refocusGameWhenRunningHint: "任务运行期间，游戏窗口失焦超过 1 秒会自动切回前台；若检测到您在连续切换窗口，会暂停自动拉回 60 秒，避免和您抢鼠标。关闭后不再干预前台窗口。",
      windowPositions: { center: "居中", unrestricted: "无限制", top_left: "左上", top_right: "右上", bottom_left: "左下", bottom_right: "右下" },
      titleKeywords: "窗口标题关键词",
      processNames: "进程名",
      classNames: "窗口类名",
      loginAutomation: "登录自动化",
      loginAutomationHint: "随机偏移始终启用；每次点击前会重复确认当前画面。",
      loginPlatform: "登录平台",
      loginAccount: "登录账号",
      followIdvLoginDefault: "跟随 IDV-LOGIN 默认账号",
      loginAdvanced: "高级设置 · 等待与点击时序",
      android: "Android",
      ios: "iOS",
      loginTimeout: "最长等待时间（秒）",
      loginRoutine: "登录后日常",
      loginRoutineHint: "进入归宿后按勾选执行；登录分享走推理之径，每日奖励走邮件一键领取，协会签到从好友入口进入；商城只领取每日免费礼包，绝不确认人民币支付。",
      shareReward: "登录分享奖励",
      shareMakeupCard: "允许登录分享使用补签卡",
      dailyReward: "每日奖励（邮件一键领取）",
      guildCheckin: "协会签到",
      storeSpecial: "商城每日免费特惠",
      storeAllowPurchase: "允许付费购买（不推荐）",
      storeAllowPurchaseHint: "默认关闭。即使打开，引擎也只把「领取」视为免费礼包，遇到「购买/支付」会立即退出。",
      battleStats: "每日三局对局奖励",
      battleStatsAfterMatches: "完成三局对局后自动领取每日奖励",
      routineStepTimeout: "单步等待（秒）",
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
      journalRunHint: "地图、难度与职业当前锁定为「厄运之女 · 新手 · 信使」；连续完成轮数填 0 为无限运行，填正整数无上限。",
      journalMap: "地图",
      journalMapDifficulty: "难度",
      journalRole: "职业",
      journalSec: "单局预算（秒）",
      journalLoop: "连续完成轮数",
      journalRunKey: "奔跑键位切换",
      journalRunKeyHint: "点击后按下想用的按键，或点鼠标右键/中键/侧键；Esc 取消。",
      journalRunKeyListening: "请按键或鼠标右键/中键/侧键（Esc 取消）",
      journalRunKeyReset: "恢复默认",
      journalLoadout: "道具搭配",
      journalLoadoutHint: "当前固定每局自动补齐「被遗忘的信仰」与「谎言之眼」，其余道具暂未开放。",
      journalLocked: "暂未开放",
      journalLiveSnap: "保存实时画面快照",
      journalSecHint: "按有效运行时间计算，暂停不计入；每局结束时停止。",
      journalLoopHint: "填 0 表示无限连续运行（直到手动停止）；填正整数则完成指定局数后自动结束，无上限。",
      journalLiveSnapHint: "每 10 秒保存最新一帧到 journal\\live_snaps，最多 120 张。",
      journalSell: "自动出售辞章",
      journalSellInterval: "出售间隔",
      journalSellEveryRound: "每局",
      journalSellEveryN: "每 N 局",
      journalSellEveryNCount: "每 N 局（N）",
      journalSellQualities: "出售品质",
      journalSellHint: "每局结算后按间隔出售背包中的辞章；识别或筛选失败会跳过本次出售，不影响下一局。其余品质待进游戏确认后补充。",
      journalDisconnectGuard: "服务器断线弹窗自动重连",
      journalCheckin: "加页手记每日签到（活动 → 每日签到）",
      journalWeeklyCapStop: "完成周上限",
      journalWeeklyCapStopHint: "达到推理之径本周积分上限（如 42000/42000）后自动停止；开启时忽略「连续完成轮数」",
      journalRewards: "自动领取每日辞章任务提交奖励",
      journalNightingale: "夜莺保底提交（最后 60 秒）",
      journalNightingaleHint: "撤离剩余 ≤60 秒仍未回准备房提交时，按 Y 打开「提交辞章」保底送回价值最高的一件物品",
      overlayTitle: "实时日志依附",
      overlayHint: "把游戏实时运行日志贴在游戏窗口旁；默认侧边栏，也可切换为左下角遮罩。",
      overlayModeLabel: "依附模式",
      overlayOff: "关闭",
      overlaySidebar: "侧边栏",
      overlayCorner: "左下角遮罩",
      overlayModeHint: "侧边栏位于游戏窗口右侧外，不影响识别；左下角遮罩覆盖部分游戏画面，任务运行时会强制优先使用 WGC 窗口捕捉。",
      overlayInteractive: "允许鼠标操作日志遮罩",
      overlayInteractiveHint: "默认点击穿透且不抢焦点，不会挡住游戏输入；开启后可以滚动日志，但落在遮罩上的点击不会再传给游戏（左下角遮罩会挡住该区域的游戏点击）。",
      overlayAlwaysOnTop: "日志遮罩始终置顶",
      overlayAlwaysOnTopHint: "任务运行期间让实时日志遮罩保持在其他窗口之上，并每秒重申一次，避免被游戏或其他置顶窗口压住；只作用于日志遮罩，不改变游戏窗口的层级。",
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
      child_session: "Desktop clone",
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
      battle_claim: ["Claim 3-Match Rewards", "Open Reasoning Path -> Battle Stats and claim daily 3-match rewards"],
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
        platform_choice: "Choosing login platform", login_landing: "Waiting for login", account_login: "Account login page", announcement: "Handling announcement", activity_popup: "Handling activity popup", home_lobby: "At lobby",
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
        "Keep the game's original window style by default and only adjust the client size and position. When enabled, the frame is removed and the window stays on top while a task runs. Standalone launches on the normal desktop honor this toggle; child sessions enforce borderless 1920×1080 for stability.",
      alwaysOnTop: "Keep game window on top",
      alwaysOnTopHint:
        "Keep the game window above other windows while a task runs. When off, the window is no longer forced on top; its client size and position are still adjusted.",
      focusGameOnStart: "Focus the game before starting a task",
      focusGameOnStartHint:
        "Bring the game window forward before a task starts so Windows' foreground lock cannot block engine input. When off, focus is left untouched.",
      refocusGameWhenRunning: "Pull the game back when focus is lost",
      refocusGameWhenRunningHint:
        "While a task runs, pull the game back to the foreground after it has been unfocused for one second. If you switch windows twice within ten seconds, auto-refocus pauses for 60 seconds so it does not fight your mouse. When off, foreground focus is never touched.",
      windowPositions: { center: "Center", unrestricted: "Unrestricted", top_left: "Top left", top_right: "Top right", bottom_left: "Bottom left", bottom_right: "Bottom right" },
      titleKeywords: "Window title keywords",
      processNames: "Process names",
      classNames: "Window classes",
      loginAutomation: "Login automation",
      loginAutomationHint:
        "Random variation is always enabled. The current screen is confirmed again before every click.",
      loginPlatform: "Login platform",
      loginAccount: "Login account",
      followIdvLoginDefault: "Use IDV-LOGIN default",
      loginAdvanced: "Advanced · wait and click timing",
      android: "Android",
      ios: "iOS",
      loginTimeout: "Maximum wait time (seconds)",
      loginRoutine: "Post-login routines",
      loginRoutineHint: "Run the selected chores after reaching the home lobby. Login share uses the logic path, daily reward claims all mail, and guild check-in opens from friends. The store routine only claims the free daily gift and never confirms a CNY payment.",
      shareReward: "Login share reward",
      shareMakeupCard: "Allow makeup card for login share",
      dailyReward: "Daily reward (mail claim all)",
      guildCheckin: "Guild check-in",
      storeSpecial: "Store free daily gift",
      storeAllowPurchase: "Allow paid purchases (not recommended)",
      storeAllowPurchaseHint: "Off by default. Even when on, the engine only treats Claim as free and backs out immediately on Buy/Pay.",
      battleStats: "Daily 3-match battle rewards",
      battleStatsAfterMatches: "Auto-claim daily reward after 3 completed matches",
      routineStepTimeout: "Per-step wait (seconds)",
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
      journalRunHint: "Map, difficulty and role are currently locked to \"Daughter of Doom · Novice · Messenger\". Set rounds to 0 for unlimited runs, or any positive number.",
      journalMap: "Map",
      journalMapDifficulty: "Difficulty",
      journalRole: "Role",
      journalSec: "Per-round budget (seconds)",
      journalLoop: "Rounds to complete",
      journalRunKey: "Run key",
      journalRunKeyHint: "Click, then press a key or the mouse right/middle/side button. Esc cancels.",
      journalRunKeyListening: "Press a key or mouse button (Esc to cancel)",
      journalRunKeyReset: "Reset",
      journalLoadout: "Loadout",
      journalLoadoutHint: "Every run automatically refills \"Forgotten Faith\" and \"Eye of Lies\"; other items are not yet unlocked.",
      journalLocked: "Locked",
      journalLiveSnap: "Save live snapshots",
      journalSecHint: "Counts active runtime only; pauses are excluded. The round stops when the budget ends.",
      journalLoopHint: "Enter 0 to run continuously until stopped, or any positive round count with no upper limit.",
      journalLiveSnapHint: "Save the latest frame every 10 seconds to journal\\live_snaps, up to 120 files.",
      journalSell: "Sell chapters automatically",
      journalSellInterval: "Sell interval",
      journalSellEveryRound: "Every round",
      journalSellEveryN: "Every N rounds",
      journalSellEveryNCount: "Every N rounds (N)",
      journalSellQualities: "Qualities to sell",
      journalSellHint: "Sells chapters from the backpack after a settled round on the chosen interval. A recognition or filter failure skips this sell and never blocks the next round. Other qualities are added after in-game confirmation.",
      journalDisconnectGuard: "Auto-reconnect on server disconnect modal",
      journalCheckin: "Journal daily check-in (Activity → Daily check-in)",
      journalWeeklyCapStop: "Stop at weekly cap",
      journalWeeklyCapStopHint: "Auto-stop when Logic Path weekly limit (e.g. 42000/42000) is reached; ignores the round limit while enabled",
      journalRewards: "Auto-claim daily badge task submission reward",
      journalNightingale: "Nightingale emergency submit (last 60s)",
      journalNightingaleHint: "When ≤60s remain during evacuation, press Y to submit the highest-value item as a fallback",
      overlayTitle: "Live log overlay",
      overlayHint: "Attach live run logs to the game window. The sidebar is the default; a bottom-left corner mask is also available.",
      overlayModeLabel: "Overlay mode",
      overlayOff: "Off",
      overlaySidebar: "Sidebar",
      overlayCorner: "Bottom-left corner",
      overlayModeHint: "The sidebar sits outside the game window on the right and does not affect recognition. The corner mask covers part of the game view, so tasks prefer WGC window capture while it is enabled.",
      overlayInteractive: "Allow mouse interaction with the log overlay",
      overlayInteractiveHint: "By default the overlay is click-through and never activates, so game input passes through. When enabled the log can be scrolled, but clicks on the overlay no longer reach the game (the corner mask will block clicks in that area).",
      overlayAlwaysOnTop: "Keep log overlay on top",
      overlayAlwaysOnTopHint: "Keep the live log overlay above other windows while a task runs and reassert every second. Only affects the overlay and never changes the game window z-order.",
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
      globalHotkeysHint: "Work globally, including while the game is in the foreground. Start launches the task selected on the Tasks page (journal by default) when idle and resumes when paused; Stop stops the current task; Toggle overlay shows or hides live logs during runs or manual preview. If a combination is already taken, registration fails with a notice and the previous shortcuts stay active.",
      hotkeyStartLabel: "Start task",
      hotkeyStopLabel: "Stop task",
      hotkeyOverlayLabel: "Toggle live log overlay",
      hotkeyStartHint: "For example Ctrl+Alt+J",
      hotkeyStopHint: "For example Ctrl+Alt+K",
      hotkeyOverlayHint: "For example Ctrl+Alt+O; works even when no task is running",
      hotkeyConflictWarning: "Duplicates start or stop shortcut; saving stays allowed, but registration may fail.",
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
  { id: "launcher", icon: "game" },
  { id: "dashboard", icon: "dashboard" },
  { id: "tasks", icon: "tasks" },
  { id: "child_session", icon: "monitor" },
  { id: "journal", icon: "journal" },
  { id: "runtime", icon: "runtime" },
  { id: "debug", icon: "debug" },
  { id: "logs", icon: "logs" },
  { id: "settings", icon: "settings" },
];
const TASK_ORDER_KEY = "idv-assistant:task-order";
function applyTaskOrder(items: TaskItem[], fallbackOrder?: string[]): TaskItem[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(TASK_ORDER_KEY) ?? "[]");
    const raw =
      Array.isArray(stored) && stored.length
        ? stored
        : Array.isArray(fallbackOrder) && fallbackOrder.length
          ? fallbackOrder
          : [];
    if (!raw.length) return items;
    const rank = new Map<string, number>();
    raw.forEach((id, idx) => { if (typeof id === "string" && !rank.has(id)) rank.set(id, idx); });
    return [...items].sort((a, b) => (rank.get(a.id) ?? 9999) - (rank.get(b.id) ?? 9999));
  } catch { return items; }
}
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
    id: "battle_claim",
    name: "battle_claim",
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
const CHAPTER_SELL_QUALITIES = [
  { id: "mythic", zh: "虚妄", en: "Mythic" },
  { id: "epic", zh: "稀世", en: "Epic" },
  { id: "rare", zh: "奇珍", en: "Rare" },
  { id: "unique", zh: "独特", en: "Unique" },
] as const;

const defaults: Settings = {
  child_session: { ...DEFAULT_CHILD_SESSION_SETTINGS },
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
    idv_login_auto_clean: false,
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
    refocus_grace_sec: 1,
    refocus_cooldown_sec: 3,
    refocus_max_per_min: 10,
    refocus_respect_user_switch: true,
    process_names: ["dwrg.exe", "IdentityV.exe"],
    title_contains: ["第五人格", "Identity V"],
    class_names: [],
  },
  capture: { backend: "wgc", idle_fps: 3, active_fps: 10 },
  hotkeys: { ...DEFAULT_HOTKEYS },
  overlay: { mode: "sidebar", always_on_top: true, reassert_sec: 1, interactive: false },
  vision: { template_threshold: 0.85, state_confirmation_count: 2 },
  automation: {
    login_platform: "android",
    login_timeout_seconds: 300,
    login_account_uuid: "",
    login_account_name: "",
    login_routine: {
      enabled: true,
      share_reward: false,
      share_use_makeup_card: false,
      daily_reward: false,
      guild_checkin: false,
      store_special: true,
      store_allow_purchase: false,
      battle_stats: true,
      battle_stats_after_matches: true,
      battle_stats_min_matches: 3,
      step_timeout_sec: 20,
    },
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
  const validQualities = new Set<string>(CHAPTER_SELL_QUALITIES.map((q) => q.id));
  const rawQualities = Array.isArray(journal?.chapter_sell_qualities)
    ? journal.chapter_sell_qualities.filter((q) => validQualities.has(q))
    : [];
  const everyN = typeof journal?.chapter_sell_every_n === "number" && Number.isFinite(journal.chapter_sell_every_n)
    ? Math.max(2, Math.min(100, Math.floor(journal.chapter_sell_every_n)))
    : defaultJournalRunSettings.chapter_sell_every_n;
  return {
    sec: journal?.sec ?? defaultJournalRunSettings.sec,
    loop: typeof journal?.loop === "number" && Number.isFinite(journal.loop)
      ? Math.max(0, Math.floor(journal.loop))
      : defaultJournalRunSettings.loop,
    map: journal?.map ?? defaultJournalRunSettings.map,
    map_difficulty: journal?.map_difficulty ?? defaultJournalRunSettings.map_difficulty,
    role: journal?.role ?? defaultJournalRunSettings.role,
    run_key: journal?.run_key ?? defaultJournalRunSettings.run_key,
    loadout_items: Array.isArray(journal?.loadout_items) ? journal.loadout_items : defaultJournalRunSettings.loadout_items,
    live_snap: journal?.live_snap ?? defaultJournalRunSettings.live_snap,
    stage: journal?.stage ?? defaultJournalRunSettings.stage,
    foreground_wait_sec: journal?.foreground_wait_sec ?? defaultJournalRunSettings.foreground_wait_sec,
    foreground_wait_poll_sec: journal?.foreground_wait_poll_sec ?? defaultJournalRunSettings.foreground_wait_poll_sec,
    chapter_sell_enabled: journal?.chapter_sell_enabled ?? defaultJournalRunSettings.chapter_sell_enabled,
    chapter_sell_interval: journal?.chapter_sell_interval === "every" ? "every" : "every_n",
    chapter_sell_every_n: everyN,
    chapter_sell_qualities: rawQualities.length ? rawQualities : defaultJournalRunSettings.chapter_sell_qualities,
    chapter_sell_confirm_dialog_probe_enabled: journal?.chapter_sell_confirm_dialog_probe_enabled ?? false,
    chapter_sell_move_empty_guard_enabled: journal?.chapter_sell_move_empty_guard_enabled ?? true,
    disconnect_guard_enabled: journal?.disconnect_guard_enabled ?? defaultJournalRunSettings.disconnect_guard_enabled,
    disconnect_max_reconnects: typeof journal?.disconnect_max_reconnects === "number" && Number.isFinite(journal.disconnect_max_reconnects)
      ? Math.max(0, Math.min(10, Math.floor(journal.disconnect_max_reconnects)))
      : defaultJournalRunSettings.disconnect_max_reconnects,
    journal_checkin: journal?.journal_checkin ?? defaultJournalRunSettings.journal_checkin,
    journal_rewards: journal?.journal_rewards ?? defaultJournalRunSettings.journal_rewards,
    nightingale_emergency_enabled: journal?.nightingale_emergency_enabled ?? defaultJournalRunSettings.nightingale_emergency_enabled,
    weekly_cap_stop_enabled: journal?.weekly_cap_stop_enabled ?? defaultJournalRunSettings.weekly_cap_stop_enabled,
    lobby_preset_check_enabled: journal?.lobby_preset_check_enabled ?? defaultJournalRunSettings.lobby_preset_check_enabled,
    difficulty: "S0",
  };
}
export function engineSettingsPayload(settings: Settings): Record<string, unknown> {
  const { journal: _journal, journal_view: _journalView, hotkeys: _hotkeys, child_session: _childSession, ...rest } = settings;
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
      ...defaultJournalRunSettings,
      sec: typeof legacy.sec === "number" ? legacy.sec : defaultJournalRunSettings.sec,
      loop: typeof legacy.loop === "number" ? legacy.loop : defaultJournalRunSettings.loop,
      map: typeof legacy.map === "string" ? legacy.map : defaultJournalRunSettings.map,
      map_difficulty: typeof legacy.map_difficulty === "string" ? legacy.map_difficulty : defaultJournalRunSettings.map_difficulty,
      role: typeof legacy.role === "string" ? legacy.role : defaultJournalRunSettings.role,
      run_key: typeof legacy.run_key === "string" ? legacy.run_key : defaultJournalRunSettings.run_key,
      loadout_items: Array.isArray(legacy.loadout_items)
        ? legacy.loadout_items.filter((v): v is string => typeof v === "string")
        : defaultJournalRunSettings.loadout_items,
      live_snap: typeof legacy.live_snap === "boolean" ? legacy.live_snap : defaultJournalRunSettings.live_snap,
      stage,
      foreground_wait_sec: typeof legacy.foreground_wait_sec === "number" ? legacy.foreground_wait_sec : defaultJournalRunSettings.foreground_wait_sec,
      foreground_wait_poll_sec: typeof legacy.foreground_wait_poll_sec === "number" ? legacy.foreground_wait_poll_sec : defaultJournalRunSettings.foreground_wait_poll_sec,
      chapter_sell_enabled: typeof legacy.chapter_sell_enabled === "boolean" ? legacy.chapter_sell_enabled : defaultJournalRunSettings.chapter_sell_enabled,
      chapter_sell_interval: legacy.chapter_sell_interval === "every" ? "every" : "every_n",
      chapter_sell_every_n: typeof legacy.chapter_sell_every_n === "number" ? legacy.chapter_sell_every_n : defaultJournalRunSettings.chapter_sell_every_n,
      chapter_sell_qualities: Array.isArray(legacy.chapter_sell_qualities)
        ? legacy.chapter_sell_qualities.filter((v): v is string => typeof v === "string")
        : defaultJournalRunSettings.chapter_sell_qualities,
      chapter_sell_confirm_dialog_probe_enabled: typeof legacy.chapter_sell_confirm_dialog_probe_enabled === "boolean"
        ? legacy.chapter_sell_confirm_dialog_probe_enabled
        : defaultJournalRunSettings.chapter_sell_confirm_dialog_probe_enabled,
      chapter_sell_move_empty_guard_enabled: typeof legacy.chapter_sell_move_empty_guard_enabled === "boolean"
        ? legacy.chapter_sell_move_empty_guard_enabled
        : defaultJournalRunSettings.chapter_sell_move_empty_guard_enabled,
      disconnect_guard_enabled: typeof legacy.disconnect_guard_enabled === "boolean"
        ? legacy.disconnect_guard_enabled
        : defaultJournalRunSettings.disconnect_guard_enabled,
      disconnect_max_reconnects: typeof legacy.disconnect_max_reconnects === "number"
        ? legacy.disconnect_max_reconnects
        : defaultJournalRunSettings.disconnect_max_reconnects,
      journal_checkin: typeof legacy.journal_checkin === "boolean"
        ? legacy.journal_checkin
        : defaultJournalRunSettings.journal_checkin,
      journal_rewards: typeof legacy.journal_rewards === "boolean"
        ? legacy.journal_rewards
        : defaultJournalRunSettings.journal_rewards,
      nightingale_emergency_enabled: typeof legacy.nightingale_emergency_enabled === "boolean"
        ? legacy.nightingale_emergency_enabled
        : defaultJournalRunSettings.nightingale_emergency_enabled,
      weekly_cap_stop_enabled: typeof legacy.weekly_cap_stop_enabled === "boolean"
        ? legacy.weekly_cap_stop_enabled
        : defaultJournalRunSettings.weekly_cap_stop_enabled,
      lobby_preset_check_enabled: typeof legacy.lobby_preset_check_enabled === "boolean"
        ? legacy.lobby_preset_check_enabled
        : defaultJournalRunSettings.lobby_preset_check_enabled,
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
  const [page, setPage] = useState<Page>("launcher");
  const [pagePhase, setPagePhase] = useState<"enter" | "leave" | "idle">(() =>
    window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "idle" : "enter");
  const [pageDirection, setPageDirection] = useState(1);
  const pendingPageRef = useRef<Page>("launcher");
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
  const [tasks, setTasks] = useState<TaskItem[]>(() => applyTaskOrder(initialTasks));
  const enabledTaskIds = tasks.filter((task) => task.enabled).map((task) => task.id).join(",");
  const enabledTaskIdsRef = useRef(enabledTaskIds);
  enabledTaskIdsRef.current = enabledTaskIds;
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
  const windowInfoRef = useRef<WindowInfo | null>(null);
  useEffect(() => { windowInfoRef.current = windowInfo; }, [windowInfo]);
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
        const rawEnabled = (loaded.tasks?.enabled ?? defaults.tasks.enabled).map((id) =>
          id === "home_book" ? "blackjack" : id,
        );
        const enabled = new Set(rawEnabled);
        const orderedTasks = applyTaskOrder(
          initialTasks.map((task) => ({ ...task, enabled: enabled.has(task.id) })),
          rawEnabled,
        );
        setTasks(orderedTasks);
        const journalState = hydrateJournal(loaded);
        const hydrated: Settings = {
          ...defaults,
          ...loaded,
          child_session: { ...DEFAULT_CHILD_SESSION_SETTINGS, ...loaded.child_session },
          tasks: { enabled: orderedTasks.filter((task) => task.enabled).map((task) => task.id) },
          app: { ...defaults.app, ...loaded.app },
          engine: { ...defaults.engine, ...loaded.engine },
          game_window: { ...defaults.game_window, ...loaded.game_window },
          capture: { ...defaults.capture, ...loaded.capture },
          hotkeys: { ...DEFAULT_HOTKEYS, ...loaded.hotkeys },
          overlay: { ...defaults.overlay, ...loaded.overlay },
          vision: { ...defaults.vision, ...loaded.vision },
          automation: {
            ...defaults.automation,
            ...loaded.automation,
            login_routine: {
              ...defaults.automation.login_routine,
              ...loaded.automation?.login_routine,
            },
          },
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
  const [runtimeSession, setRuntimeSession] = useState<RuntimeSessionInfo>({
    in_child_session: false,
    session_id: 0,
    auto_launch_game: false,
    auto_start_journal: false,
    auto_start_mode: "off",
  });
  const [childAutoStartBanner, setChildAutoStartBanner] = useState<string | null>(null);
  const childAutoStartStartedRef = useRef(false);
  const childAutoStartCancelledRef = useRef(false);
  useEffect(() => {
    if (!isTauri()) return;
    let active = true;
    void bridge
      .childSessionRuntimeInfo()
      .then((info) => { if (active) setRuntimeSession(info); })
      .catch(() => undefined);
    return () => { active = false; };
  }, []);
  useEffect(() => {
    if (!settingsLoaded || !runtimeSession.in_child_session || childAutoStartStartedRef.current) return;
    const autoStartMode =
      runtimeSession.auto_start_mode === "off" || runtimeSession.auto_start_mode === "journal" || runtimeSession.auto_start_mode === "queue"
        ? runtimeSession.auto_start_mode
        : runtimeSession.auto_start_journal
          ? "journal"
          : "off";
    if (!runtimeSession.auto_launch_game && autoStartMode === "off") return;
    childAutoStartStartedRef.current = true;
    childAutoStartCancelledRef.current = false;
    const sleep = (ms: number) => new Promise((resolve) => window.setTimeout(resolve, ms));
    void (async () => {
      const zh = languageRef.current === "zh-CN";
      try {
        if (runtimeSession.auto_launch_game && !childAutoStartCancelledRef.current) {
          setChildAutoStartBanner(zh ? "桌面分身正在自动启动第五人格…" : "Desktop clone is launching Identity V…");
          try {
            if (!(await bridge.getLauncherStatus()).component_path) {
              appendLog("warning", zh ? "分身自动启动跳过：尚未配置官方登录组件" : "Clone auto-launch skipped: login component not configured", "child_session", true);
            } else {
              const exePath = await bridge.locateGame(settings.game_window.executable_path);
              if (!childAutoStartCancelledRef.current) await bridge.launchGame(exePath);
            }
          } catch (error) {
            appendLog("warning", `${zh ? "分身自动启动游戏未完成：" : "Clone auto-launch game failed: "}${asMessage(error)}`, "child_session", true);
          }
        }
        if (autoStartMode !== "off" && !childAutoStartCancelledRef.current) {
          const isQueue = autoStartMode === "queue";
          setChildAutoStartBanner(
            isQueue
              ? zh ? "等待第五人格窗口就绪后自动按顺序开启任务队列…" : "Waiting for Identity V window to auto-start task queue…"
              : zh ? "等待第五人格窗口就绪后自动开始加页手记（如首次登录请先完成登录）…" : "Waiting for Identity V window to auto-start Journal…",
          );
          if (["stopped", "error"].includes(engineStatusRef.current)) {
            await bridge.startEngine().catch(() => {});
            for (let i = 0; i < 25 && !childAutoStartCancelledRef.current && ["stopped", "starting", "error"].includes(engineStatusRef.current); i += 1) {
              await sleep(1000);
            }
          }
          let found = false;
          for (let i = 0; i < 60 && !childAutoStartCancelledRef.current; i += 1) {
            await bridge.detectWindow().catch(() => {});
            await sleep(1500);
            if (windowInfoRef.current?.found) { found = true; break; }
            await sleep(1500);
          }
          if (found && !childAutoStartCancelledRef.current) {
            const queue = isQueue
              ? enabledTaskIdsRef.current.split(",").filter(Boolean)
              : ["login_lobby", "journal"];
            if (!queue.length) {
              appendLog("warning", zh ? "分身自动任务队列跳过：当前未勾选任何已启用任务" : "Clone auto-start queue skipped: no enabled tasks", "child_session", true);
            } else {
              appendLog(
                "info",
                isQueue
                  ? zh ? `分身内已检测到第五人格窗口，按顺序启动任务队列：${queue.join(" → ")}` : `Game window detected in clone; starting task queue: ${queue.join(" -> ")}`
                  : zh ? "分身内已检测到第五人格窗口，自动开始加页手记" : "Game window detected in clone; starting Journal task",
                "child_session",
                true,
              );
              await sendEngineCommand("分身自动任务", { type: "start_tasks", tasks: queue });
            }
          } else if (!childAutoStartCancelledRef.current) {
            appendLog("warning", zh ? "等待第五人格窗口超时，未自动启动任务" : "Timed out waiting for game window in clone", "child_session", true);
          }
        }
      } finally {
        setChildAutoStartBanner(null);
      }
    })();
  }, [settingsLoaded, runtimeSession, settings.game_window.executable_path, appendLog, sendEngineCommand]);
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
    const container = workspaceRef.current?.querySelector<HTMLElement>(".page-content");
    if (container) { container.tabIndex = -1; container.focus({preventScroll: true}); }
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
  const [hostLaunchRequest, setHostLaunchRequest] = useState(0);
  useEffect(() => {
    if (!isTauri()) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    void bridge
      .onHostLaunchGame(() => {
        if (disposed) return;
        navigate("launcher");
        setHostLaunchRequest((value) => value + 1);
      })
      .then((stop) => {
        if (disposed) stop();
        else unlisten = stop;
      })
      .catch(() => undefined);
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [navigate]);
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
    launcher: <GameLauncher language={language} appSettings={settings.app} onAppSettingsChange={(app) => setSettings((current) => ({...current, app}))} automationSettings={settings.automation} onAutomationChange={(automation) => setSettings((current) => ({...current, automation}))} executablePath={settings.game_window.executable_path}
      gameWindow={settings.game_window}
      onGameWindowChange={(game_window) => setSettings((previous) => ({ ...previous, game_window }))}
      hostLaunchRequest={hostLaunchRequest}
      onHostLaunchHandled={() => setHostLaunchRequest(0)}
      onLog={(message) => appendLog("info", message, "launcher", true)}
      onExecutableChange={(executable_path) => setSettings((previous) => ({ ...previous, game_window: { ...previous.game_window, executable_path } }))} />,
    child_session: <ChildSessionPage
      language={language}
      settings={settings}
      onSettingsChange={(patch) => setSettings((previous) => ({
        ...previous,
        child_session: { ...DEFAULT_CHILD_SESSION_SETTINGS, ...previous.child_session, ...patch },
      }))}
      runtimeSession={runtimeSession}
      onNotice={setNotice}
      onLog={(message) => appendLog("info", message, "child_session", true)}
    />,
    journal: <JournalPage language={language} settings={{ ...defaultJournalSettings, ...settings.journal_view }} onSettingsChange={(journal) => setSettings((previous) => ({ ...previous, journal_view: journal }))}
      onLog={message => appendLog("info", message, "journal.recognition", true)}
      recognition={journalRecognition.view} onRecognize={() => void journalRecognition.start()} onCancelRecognition={journalRecognition.cancel} shortcut={settings.app.recognition_hotkey} floorShortcut={settings.app.floor_hotkey}
      onNotice={setNotice}
      journalEvent={journalProgress}
      journalStatus={tasks.find((task) => task.id === "journal")?.status ?? "idle"}
      onCommand={sendEngineCommand} />,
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
      updatePanel={<UpdatePanel settings={settings} loaded={settingsLoaded} expanded={settingsLoaded}
        onSettingsChange={app => setSettings(previous => ({ ...previous, app }))}
        onOpen={() => navigate("settings")} />}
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
            {page !== "settings" && <UpdatePanel settings={settings} loaded={settingsLoaded} expanded={false}
              onSettingsChange={(app) => setSettings((previous) => ({ ...previous, app }))}
              onOpen={() => navigate("settings")} />}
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
            {childAutoStartBanner && <div className="child-autostart-banner" role="status"><span>{childAutoStartBanner}</span><button onClick={() => { childAutoStartCancelledRef.current = true; setChildAutoStartBanner(null); }}>{language === "zh-CN" ? "取消自动衔接" : "Cancel auto-start"}</button></div>}
            {!settingsLoaded && ["settings", "tasks", "launcher", "child_session", "journal"].includes(page) ? <section className="panel" role={settingsLoadError ? "alert" : "status"}><h2>{language === "zh-CN" ? "读取设置" : "Loading settings"}</h2><p>{settingsLoadError || (language === "zh-CN" ? "正在读取配置…" : "Reading configuration…")}</p>{settingsLoadError && <button onClick={() => setSettingsLoadAttempt(value => value + 1)}>{language === "zh-CN" ? "重新加载" : "Reload settings"}</button>}</section> : content}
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
            <p>{snapshot.taskStatus && snapshot.taskStatus !== "idle" ? `${t.taskState}${statusLabel(snapshot.taskStatus as TaskItem["status"], language)}` : t.noTask}</p>
          </header>
          <dl className="overview-stats">
            <div><dt>{t.process}</dt><dd>{snapshot.pid ? `#${snapshot.pid}` : t.notStarted}</dd></div>
            <div><dt>{t.heartbeat}</dt><dd>{snapshot.heartbeatAgeSeconds == null ? "—" : `${snapshot.heartbeatAgeSeconds.toFixed(1)} s`}</dd></div>
            <div><dt>{t.enabledTasks}</dt><dd>{String(tasks.filter((task) => task.enabled).length)}</dd></div>
            <div><dt>{t.version}</dt><dd>{snapshot.engineVersion ?? "—"}</dd></div>
          </dl>
          <div className="overview-block">
            <div className="panel-title">
              <div><h3>{t.overview}</h3><p>{t.overviewHint}</p></div>
              <button className="link-button" onClick={() => onNavigate("tasks")}>{t.manage}</button>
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
              {!progress.result && <small>{language === "zh-CN" ? "下一步：" : "Next: "}{({ review_and_resume: ["检查原因后恢复任务", "Review the cause, then resume"], recover_window: ["等待窗口恢复", "Wait for window recovery"], wait_for_screen: ["等待目标画面并确认", "Wait for and confirm the expected screen"], observe_match: ["继续识别对局状态", "Continue observing the match"], recognize_and_continue: ["识别画面后继续", "Recognize the screen and continue"] }[progress.nextAction ?? "recognize_and_continue"] ?? ["等待识别结果", "Wait for recognition"])[language === "zh-CN" ? 0 : 1]}</small>}
            </div>}
          </div>
        </section>
        <aside className="overview-side">
          <section className="panel overview-log">
            <div className="panel-title">
              <div><h3>{t.logs}</h3><p>{t.logsHint}</p></div>
              <button className="link-button" onClick={() => onNavigate("logs")}>{t.viewLogs}</button>
            </div>
            <ol className="log-peek">
              {logs.length ? logs.slice(-7).reverse().map((entry) => (
                <li key={entry.id} className={`log-peek-row ${entry.level}`}><time>{entry.at}</time><span>{messageLanguage(entry.message, language)}</span></li>
              )) : <li className="log-peek-empty">{t.noLogs}</li>}
            </ol>
          </section>
          <div className="overview-actions">
            <button disabled={pending === "stop" || (state === "stopped" && !pending) || state === "stopping"} onClick={onStop}>{pending === "stop" ? (language === "zh-CN" ? "停止中…" : "Stopping…") : t.stop}</button>
            <button disabled={!!pending || state === "starting" || state === "stopping"} onClick={onRestart}>{pending === "restart" ? (language === "zh-CN" ? "重启中…" : "Restarting…") : t.restart}</button>
            <button className="primary" disabled={!!pending || !["stopped", "error"].includes(state)} onClick={onStart}>{pending === "start" ? (language === "zh-CN" ? "启动中…" : "Starting…") : t.start}</button>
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
  const [dragTaskId, setDragTaskId] = useState<string | null>(null);
  const [dragOverTaskId, setDragOverTaskId] = useState<string | null>(null);
  const taskListRef = useRef<HTMLDivElement>(null);
  const dragOverRef = useRef<string | null>(null);
  const reorderTasks = (fromId: string, toId: string) => {
    if (!fromId || !toId || fromId === toId) return;
    onChange((current) => {
      const fromIdx = current.findIndex((item) => item.id === fromId);
      const toIdx = current.findIndex((item) => item.id === toId);
      if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return current;
      const next = [...current];
      const [moved] = next.splice(fromIdx, 1);
      next.splice(toIdx, 0, moved);
      try { localStorage.setItem(TASK_ORDER_KEY, JSON.stringify(next.map((item) => item.id))); } catch { /* ignore */ }
      return next;
    });
  };
  useEffect(() => {
    if (!dragTaskId) return;
    const onMove = (event: PointerEvent) => {
      const list = taskListRef.current;
      if (!list) return;
      const blocks = Array.from(list.querySelectorAll<HTMLElement>("[data-task-id]"));
      let target: string | null = null;
      for (const el of blocks) {
        const rect = el.getBoundingClientRect();
        if (event.clientY >= rect.top && event.clientY <= rect.bottom) {
          target = el.dataset.taskId ?? null;
          break;
        }
      }
      if (!target && blocks.length) {
        const first = blocks[0].getBoundingClientRect();
        const last = blocks[blocks.length - 1].getBoundingClientRect();
        if (event.clientY < first.top) target = blocks[0].dataset.taskId ?? null;
        else if (event.clientY > last.bottom) target = blocks[blocks.length - 1].dataset.taskId ?? null;
      }
      if (target && target !== dragOverRef.current) {
        dragOverRef.current = target;
        setDragOverTaskId(target);
      }
    };
    const onUp = () => {
      const toId = dragOverRef.current;
      if (toId && toId !== dragTaskId) reorderTasks(dragTaskId, toId);
      dragOverRef.current = null;
      setDragTaskId(null);
      setDragOverTaskId(null);
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
  }, [dragTaskId]);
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
  const updateLoginRoutine = (patch: Partial<Settings["automation"]["login_routine"]>) =>
    setSettings({
      ...settings,
      automation: {
        ...settings.automation,
        login_routine: { ...defaults.automation.login_routine, ...settings.automation.login_routine, ...patch },
      },
    });
  const updateJournal = (patch: Partial<JournalRunSettings>) =>
    setSettings({ ...settings, journal: { ...defaultJournalRunSettings, ...settings.journal, ...patch } });
  const [loginAccounts, setLoginAccounts] = useState<LoginAccountList | null>(null);
  const [loginAccountsError, setLoginAccountsError] = useState("");
  const [loginAccountBusy, setLoginAccountBusy] = useState(false);
  useEffect(() => {
    if (editingTask !== "login_lobby" || !isTauri()) return;
    let cancelled = false;
    setLoginAccountBusy(true);
    setLoginAccountsError("");
    bridge.listLoginAccounts().then((list) => { if (!cancelled) setLoginAccounts(list); })
      .catch((error) => { if (!cancelled) { setLoginAccounts(null); setLoginAccountsError(String(error)); } })
      .finally(() => { if (!cancelled) setLoginAccountBusy(false); });
    return () => { cancelled = true; };
  }, [editingTask]);
  const selectLoginAccount = async (uuid: string) => {
    const account = loginAccounts?.accounts.find((item) => item.uuid === uuid);
    setLoginAccountsError("");
    try {
      await bridge.selectLoginAccount(uuid, account?.name ?? "");
      updateAutomation({ login_account_uuid: uuid, login_account_name: account?.name ?? "" });
      setLoginAccounts((current) => current && { ...current, selectedUuid: uuid });
    } catch (error) { setLoginAccountsError(String(error)); }
  };
  const [capturingRunKey, setCapturingRunKey] = useState(false);
  const runKeyBtnRef = useRef<HTMLButtonElement>(null);
  useEffect(() => { if (editingTask !== "journal") setCapturingRunKey(false); }, [editingTask]);
  useEffect(() => {
    if (!capturingRunKey) return;
    const apply = (key: string) => { updateJournal({ run_key: key }); setCapturingRunKey(false); };
    const onKeyDown = (event: KeyboardEvent) => {
      event.preventDefault(); event.stopPropagation();
      const mapped = keyEventToRunKey(event);
      if (mapped === "CANCEL") setCapturingRunKey(false);
      else if (mapped) apply(mapped);
    };
    const onMouseDown = (event: MouseEvent) => {
      if (event.button === 2) { event.preventDefault(); event.stopPropagation(); return; }
      const mapped = mouseButtonToRunKey(event.button);
      if (mapped) { event.preventDefault(); event.stopPropagation(); apply(mapped); return; }
      if (event.button === 0 && !runKeyBtnRef.current?.contains(event.target as Node | null)) {
        event.preventDefault(); setCapturingRunKey(false);
      }
    };
    const suppressMouse = (event: MouseEvent) => { if (event.button >= 1) { event.preventDefault(); event.stopPropagation(); } };
    const onContext = (event: MouseEvent) => { event.preventDefault(); event.stopPropagation(); apply("mouse_right"); };
    window.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("mousedown", onMouseDown, true);
    window.addEventListener("mouseup", suppressMouse, true);
    window.addEventListener("auxclick", suppressMouse, true);
    window.addEventListener("contextmenu", onContext, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("mousedown", onMouseDown, true);
      window.removeEventListener("mouseup", suppressMouse, true);
      window.removeEventListener("auxclick", suppressMouse, true);
      window.removeEventListener("contextmenu", onContext, true);
    };
  }, [capturingRunKey]);
  const selectedMap = normalizeJournalMap(settings.journal?.map);
  const mapMeta = JOURNAL_MAPS.find((item) => item.id === selectedMap) ?? JOURNAL_MAPS[0];
  const selectedDifficulty = normalizeJournalDifficulty(selectedMap, settings.journal?.map_difficulty);
  const selectedRole = normalizeJournalRole(settings.journal?.role);
  const selectedRunKey = normalizeRunKey(settings.journal?.run_key);
  const lockedSuffix = language === "zh-CN" ? `（${labels.journalLocked}）` : ` (${labels.journalLocked})`;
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
        </button></div>
      </div>
      <div className="task-list" ref={taskListRef}>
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
            <div
              className={`task-block${dragTaskId === task.id ? " is-dragging" : ""}${dragOverTaskId === task.id && dragTaskId !== task.id ? " is-drag-over" : ""}`}
              key={task.id}
              data-task-id={task.id}
            >
            <article className="task-card" data-enabled={task.enabled}>
              <button
                type="button"
                className="task-drag-handle"
                disabled={hasActiveTask}
                title={language === "zh-CN" ? "按住拖动调整任务顺序" : "Hold and drag to reorder"}
                aria-label={language === "zh-CN" ? `拖动${name}` : `Drag ${name}`}
                onPointerDown={(event) => {
                  if (event.button !== 0 || hasActiveTask) return;
                  event.preventDefault();
                  dragOverRef.current = task.id;
                  setDragTaskId(task.id);
                  setDragOverTaskId(task.id);
                }}
              >⋮⋮</button>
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
                <label>{labels.journalMap}
                  <select value={selectedMap} onChange={(event) => {
                    const nextMap = normalizeJournalMap(event.target.value);
                    updateJournal({ map: nextMap, map_difficulty: normalizeJournalDifficulty(nextMap, settings.journal?.map_difficulty) });
                  }}>
                    {JOURNAL_MAPS.map((item) => <option key={item.id} value={item.id} disabled={!item.unlocked}>{language === "zh-CN" ? item.zh : item.en}{item.unlocked ? "" : lockedSuffix}</option>)}
                  </select>
                </label>
                <label>{labels.journalMapDifficulty}
                  <select value={selectedDifficulty} onChange={(event) => updateJournal({ map_difficulty: normalizeJournalDifficulty(selectedMap, event.target.value) })}>
                    {mapMeta.difficulties.map((diffId) => {
                      const diff = JOURNAL_DIFFICULTIES[diffId];
                      const ok = mapMeta.unlocked && diff.unlocked;
                      return <option key={diffId} value={diffId} disabled={!ok}>{language === "zh-CN" ? diff.zh : diff.en}{ok ? "" : lockedSuffix}</option>;
                    })}
                  </select>
                </label>
                <label>{labels.journalRole}
                  <select value={selectedRole} onChange={(event) => updateJournal({ role: normalizeJournalRole(event.target.value) })}>
                    {Object.values(JOURNAL_ROLES).map((item) => <option key={item.id} value={item.id} disabled={!item.unlocked}>{language === "zh-CN" ? item.zh : item.en}{item.unlocked ? "" : lockedSuffix}</option>)}
                  </select>
                </label>
                <label>{labels.journalLoop}
                  <NumberInput language={language} min="0" step="1" disabled={Boolean(settings.journal?.weekly_cap_stop_enabled)} value={settings.journal?.loop ?? defaultJournalRunSettings.loop} onValue={(loop) => updateJournal({ loop: Math.max(0, Math.floor(loop)) })} />
                </label>
                <div className="task-toggle" title={labels.journalWeeklyCapStopHint}>
                  <span>{labels.journalWeeklyCapStop}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalWeeklyCapStop} checked={settings.journal?.weekly_cap_stop_enabled ?? false} onChange={(event) => updateJournal({ weekly_cap_stop_enabled: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <p>{labels.journalWeeklyCapStopHint}</p>
                <div className="task-key-capture">
                  <div className="task-key-capture-text"><span>{labels.journalRunKey}</span><small>{capturingRunKey ? labels.journalRunKeyListening : labels.journalRunKeyHint}</small></div>
                  <div className="task-key-capture-controls">
                    <button ref={runKeyBtnRef} type="button" className={`task-key-btn${capturingRunKey ? " is-capturing" : ""}`} aria-label={labels.journalRunKey} aria-pressed={capturingRunKey} onClick={() => setCapturingRunKey((value) => !value)}>
                      {capturingRunKey ? labels.journalRunKeyListening : formatRunKey(selectedRunKey, language)}
                    </button>
                    <button type="button" className="task-key-reset" disabled={selectedRunKey === "shift"} onClick={() => updateJournal({ run_key: "shift" })}>{labels.journalRunKeyReset}</button>
                  </div>
                </div>
                <div className="task-loadout-group">
                  <span>{labels.journalLoadout}</span>
                  <div className="task-loadout-grid">
                    {JOURNAL_LOADOUT_ITEMS.map((item) => <label className="task-loadout-item" key={item.id}>
                      <input type="checkbox" checked={item.lockedChecked} disabled />
                      <span>{language === "zh-CN" ? item.zh : item.en}</span>
                      {item.unlocked ? null : <em>{labels.journalLocked}</em>}
                    </label>)}
                  </div>
                  <p>{labels.journalLoadoutHint}</p>
                </div>
                <div className="task-toggle">
                  <span>{labels.journalLiveSnap}</span>
                  <label className="switch"><input type="checkbox" aria-label={labels.journalLiveSnap} checked={settings.journal?.live_snap ?? false} onChange={(event) => updateJournal({ live_snap: event.target.checked })} /><span /></label>
                </div>
                <div className="task-toggle">
                  <span>{labels.journalDisconnectGuard}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalDisconnectGuard} checked={settings.journal?.disconnect_guard_enabled ?? true} onChange={(event) => updateJournal({ disconnect_guard_enabled: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <div className="task-toggle">
                  <span>{labels.journalCheckin}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalCheckin} checked={settings.journal?.journal_checkin ?? true} onChange={(event) => updateJournal({ journal_checkin: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <div className="task-toggle">
                  <span>{labels.journalRewards}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalRewards} checked={settings.journal?.journal_rewards ?? false} onChange={(event) => updateJournal({ journal_rewards: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <div className="task-toggle" title={labels.journalNightingaleHint}>
                  <span>{labels.journalNightingale}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalNightingale} checked={settings.journal?.nightingale_emergency_enabled ?? true} onChange={(event) => updateJournal({ nightingale_emergency_enabled: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <div className="task-toggle">
                  <span>{labels.journalSell}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.journalSell} checked={settings.journal?.chapter_sell_enabled ?? false} onChange={(event) => updateJournal({ chapter_sell_enabled: event.target.checked })} />
                    <span />
                  </label>
                </div>
                {(settings.journal?.chapter_sell_enabled ?? false) && <>
                  <label>{labels.journalSellInterval}
                    <select value={settings.journal?.chapter_sell_interval === "every" ? "every" : "every_n"} onChange={(event) => updateJournal({ chapter_sell_interval: event.target.value === "every" ? "every" : "every_n" })}>
                      <option value="every">{labels.journalSellEveryRound}</option>
                      <option value="every_n">{labels.journalSellEveryN}</option>
                    </select>
                  </label>
                  {(settings.journal?.chapter_sell_interval ?? "every_n") === "every_n" && <label>{labels.journalSellEveryNCount}
                    <NumberInput language={language} min="2" max="100" step="1" value={settings.journal?.chapter_sell_every_n ?? 5} onValue={(n) => updateJournal({ chapter_sell_every_n: Math.max(2, Math.min(100, Math.floor(n))) })} />
                  </label>}
                  <div className="task-loadout-group">
                    <span>{labels.journalSellQualities}</span>
                    <div className="task-loadout-grid">
                      {CHAPTER_SELL_QUALITIES.map((q) => {
                        const selected = new Set(settings.journal?.chapter_sell_qualities ?? ["unique"]);
                        return <label className="task-loadout-item" key={q.id}>
                          <input type="checkbox" checked={selected.has(q.id)} onChange={(event) => {
                            const next = new Set(selected);
                            if (event.target.checked) next.add(q.id); else next.delete(q.id);
                            updateJournal({ chapter_sell_qualities: [...next] });
                          }} />
                          <span>{language === "zh-CN" ? q.zh : q.en}</span>
                        </label>;
                      })}
                    </div>
                    <p>{labels.journalSellHint}</p>
                  </div>
                </>}
                <p>{labels.journalRunHint}</p>
              </> : task.id === "login_lobby" ? <>
                <label>{labels.loginPlatform}
                  <select value={settings.automation.login_platform} onChange={(event) => updateAutomation({ login_platform: event.target.value as Settings["automation"]["login_platform"] })}>
                    <option value="android">{labels.android}</option>
                    <option value="ios">{labels.ios}</option>
                  </select>
                </label>
                <label>{labels.loginAccount}
                  <select aria-label={labels.loginAccount} value={settings.automation.login_account_uuid ?? ""} disabled={loginAccountBusy} onChange={(event) => void selectLoginAccount(event.target.value)}>
                    <option value="">{labels.followIdvLoginDefault}</option>
                    {(loginAccounts?.accounts ?? []).map((account) => <option key={account.uuid} value={account.uuid}>{account.name}{account.channel ? ` · ${account.channel}` : ""}</option>)}
                  </select>
                </label>
                {loginAccountsError && <p role="alert">{loginAccountsError}</p>}
                <details className="advanced-settings task-advanced">
                  <summary>{labels.loginAdvanced}</summary>
                  <div className="task-advanced-grid">
                    <label>{labels.loginTimeout}
                      <NumberInput language={language} min="30" max="900" value={settings.automation.login_timeout_seconds} onValue={login_timeout_seconds => updateAutomation({login_timeout_seconds})} />
                    </label>
                    {timingFields.map(([key, label, min, max]) => <label key={key}>{label}
                      <NumberInput language={language} min={min} max={max} value={settings.automation[key]} onValue={value => updateAutomation({[key]: value})} />
                    </label>)}
                    <label>{labels.routineStepTimeout}
                      <NumberInput language={language} min="5" max="120" value={settings.automation.login_routine.step_timeout_sec} onValue={step_timeout_sec => updateLoginRoutine({step_timeout_sec})} />
                    </label>
                  </div>
                </details>
                <h3>{labels.loginRoutine}</h3>
                <p>{labels.loginRoutineHint}</p>
                {([
                  ["share_reward", labels.shareReward],
                  ["daily_reward", labels.dailyReward],
                  ["guild_checkin", labels.guildCheckin],
                  ["store_special", labels.storeSpecial],
                  ["battle_stats", labels.battleStats],
                ] as const).map(([key, label]) => <div className="task-toggle" key={key}><span>{label}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={label} checked={Boolean(settings.automation.login_routine[key])} onChange={(event) => updateLoginRoutine({ [key]: event.target.checked })} />
                    <span />
                  </label>
                </div>)}
                {settings.automation.login_routine.battle_stats && <div className="task-toggle"><span>{labels.battleStatsAfterMatches}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.battleStatsAfterMatches} checked={Boolean(settings.automation.login_routine.battle_stats_after_matches)} onChange={(event) => updateLoginRoutine({ battle_stats_after_matches: event.target.checked })} />
                    <span />
                  </label>
                </div>}
                {settings.automation.login_routine.share_reward && <div className="task-toggle"><span>{labels.shareMakeupCard}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.shareMakeupCard} checked={settings.automation.login_routine.share_use_makeup_card} onChange={(event) => updateLoginRoutine({ share_use_makeup_card: event.target.checked })} />
                    <span />
                  </label>
                </div>}
                <div className="task-toggle"><span>{labels.storeAllowPurchase}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.storeAllowPurchase} checked={settings.automation.login_routine.store_allow_purchase} onChange={(event) => updateLoginRoutine({ store_allow_purchase: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <p>{labels.storeAllowPurchaseHint}</p>
              </> : task.id === "battle_claim" ? <>
                <div className="task-toggle"><span>{labels.battleStatsAfterMatches}</span>
                  <label className="switch">
                    <input type="checkbox" aria-label={labels.battleStatsAfterMatches} checked={Boolean(settings.automation.login_routine.battle_stats_after_matches)} onChange={(event) => updateLoginRoutine({ battle_stats_after_matches: event.target.checked })} />
                    <span />
                  </label>
                </div>
                <label>{labels.routineStepTimeout}
                  <NumberInput language={language} min="5" max="120" value={settings.automation.login_routine.step_timeout_sec} onValue={step_timeout_sec => updateLoginRoutine({step_timeout_sec})} />
                </label>
              </> : <>
                <div className="task-toggle"><span>{t.infiniteLoop}</span>
                  <label className="switch"><input type="checkbox" aria-label={t.infiniteLoop} checked={settings.automation[loopKey]} onChange={(event) => updateAutomation({ [loopKey]: event.target.checked })} /><span /></label>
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
      <div className="task-actions">
        <button disabled={!hasActiveTask || commandPending} onClick={() => {
          setPendingCommand({ type: "stop", afterRevision: taskControlEvent.revision });
          onCommand(t.stopTask, { type: "stop_task" }).then((sent) => { if (!sent) setPendingCommand(null); }, () => setPendingCommand(null));
        }}>{pendingCommand?.type === "stop" ? (language === "zh-CN" ? "停止中…" : "Stopping…") : (language === "zh-CN" ? "停止任务与队列" : "Stop task and queue")}</button>
        <button className="primary" disabled={!enabledTasks.length || hasActiveTask || commandPending} onClick={() => void startFirst()}>
          {(pendingCommand?.type === "start" || startPending) && !pendingCommand?.taskId ? (language === "zh-CN" ? "启动检查中…" : "Checking before start…") : t.startEnabled}
        </button>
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
      const message = translations[language].actionFailed(label, asMessage(error));
      appendLog("error", message, "debug");
      setNotice(language === "zh-CN" ? "操作未完成" : "Action failed", true, asMessage(error));
    } finally { setBusy(null); }
  };
  const sendInput = async (label: string, action: Record<string, unknown>) =>
    request(label, async () => {
      if (!developerInputEnabled) await bridge.inputTest({ type: "set_enabled", enabled: true });
      await bridge.inputTest(action);
    });
  const dash = "—";
  const matchReasons = windowInfo?.match_reasons?.map((reason) => t.matchReasonLabels[reason as keyof typeof t.matchReasonLabels] ?? reason);
  const zh = language === "zh-CN";
  return (
    <div className="debug-page">
      {diagnosticError && (
        <section className="diagnostic-error" role="alert">
          <strong>{t.errorTitle}</strong>
          <span>{messageLanguage(diagnosticError.message ?? diagnosticError.code ?? "", language)}</span>
          {diagnosticError.request_id && <small>{t.requestId}: {diagnosticError.request_id}</small>}
        </section>
      )}
      <div className="debug-tabs" role="tablist" aria-label={zh ? "诊断视图" : "Diagnostics views"}>
        <button type="button" role="tab" aria-selected={tab === "capture"} className={`debug-tab${tab === "capture" ? " is-active" : ""}`} onClick={() => setTab("capture")}>{zh ? "捕捉诊断" : "Capture"}</button>
        <button type="button" role="tab" aria-selected={tab === "dev"} className={`debug-tab${tab === "dev" ? " is-active" : ""}`} onClick={() => setTab("dev")}>{zh ? "开发工具" : "Developer tools"}</button>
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
            </> : <b>{zh ? "尚未检测窗口" : "No window detected"}</b>}
          </p>
        </div>
        <section className="debug-card">
          <div className="debug-card-head">
            <h2>{t.preview}</h2>
            <span>{frame ? <>{zh ? "最近一帧" : "Latest frame"} <b>{frame.captured_at ?? dash}</b></> : (zh ? "尚未捕获" : "No frame yet")}</span>
          </div>
          <div className="debug-card-body">
            <div className={`debug-stage${frame?.imageUrl ? " has-frame" : ""}`}>
              {frame?.imageUrl ? <img src={frame.imageUrl} alt={t.captureAlt} />
                : frame ? <span>{frame.width} × {frame.height}<small>{frame.source ?? "unknown"} · {frame.path}</small></span>
                : <span className="debug-empty"><b>{t.noFrame}</b><small>{zh ? "捕获后在这里显示 16:9 游戏画面" : "The captured 16:9 frame appears here"}</small></span>}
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
                  <button type="button" disabled={!frame?.path} onClick={() => { void bridge.openScreenshotsDirectory().catch(() => {}); }}>{zh ? "打开目录" : "Open folder"}</button>
                  <button type="button" disabled={!frame?.path} onClick={() => { if (frame?.path) navigator.clipboard?.writeText(frame.path).then(() => setNotice(zh ? "路径已复制" : "Path copied")).catch(() => {}); }}>{zh ? "复制路径" : "Copy path"}</button>
                </div>
              </div>
            </aside>
          </div>
        </section>
        <div className="debug-actions debug-page-actions">
          <button type="button" className="ghost" disabled={Boolean(busy)} onClick={() => void request(t.detectWindow, bridge.detectWindow, true)}>{busy === t.detectWindow ? (zh ? "检查中…" : "Checking…") : t.detect}</button>
          <button type="button" className="primary" disabled={Boolean(busy)} onClick={() => void request(t.captureFrame, bridge.captureFrame, true)}>{busy === t.captureFrame ? (zh ? "捕获中…" : "Capturing…") : t.capture}</button>
        </div>
        {windowInfo && <details className="debug-drawer">
          <summary>
            <span className="debug-drawer-title">{t.gameWindow}</span>
            <span className="debug-drawer-summary">{windowInfo ? [windowInfo.title || dash, [windowInfo.process_name, windowInfo.process_id && `#${windowInfo.process_id}`].filter(Boolean).join(" "), windowInfo.is_foreground == null ? "" : windowInfo.is_foreground ? t.foreground : t.background, windowInfo.client_rect ? `${windowInfo.client_rect.width ?? "?"} × ${windowInfo.client_rect.height ?? "?"}` : ""].filter(Boolean).join(" · ") : (zh ? "尚未检测" : "Not detected yet")}</span>
            <i className="debug-drawer-caret" aria-hidden="true" />
          </summary>
          <dl className="debug-spec">
            <div><dt>{t.title}</dt><dd>{windowInfo.title || dash}</dd></div>
            <div><dt>{t.process}</dt><dd>{[windowInfo.process_name, windowInfo.process_id && `#${windowInfo.process_id}`].filter(Boolean).join(" ") || dash}</dd></div>
            <div><dt>{t.className}</dt><dd>{windowInfo.class_name || dash}</dd></div>
            <div><dt>{t.clientRect}</dt><dd>{windowInfo.client_rect ? `(${windowInfo.client_rect.left ?? "?"}, ${windowInfo.client_rect.top ?? "?"}) · ${windowInfo.client_rect.width ?? "?"} × ${windowInfo.client_rect.height ?? "?"}` : dash}</dd></div>
            <div><dt>{t.dpi}</dt><dd>{windowInfo.dpi_scale == null ? dash : `${windowInfo.dpi_scale}×`}</dd></div>
            <div><dt>{t.windowState}</dt><dd>{windowInfo.is_foreground == null && windowInfo.is_minimized == null ? dash : `${windowInfo.is_foreground ? t.foreground : t.background} · ${windowInfo.is_minimized ? t.minimized : t.restored}`}</dd></div>
            <div><dt>{t.responding}</dt><dd>{windowInfo.is_responding == null ? dash : windowInfo.is_responding ? t.responsive : t.unresponsive}</dd></div>
            <div><dt>{t.matchReasons}</dt><dd>{matchReasons?.length ? matchReasons.join(zh ? "、" : ", ") : dash}</dd></div>
            <div><dt>{t.captureBackend}</dt><dd>{windowInfo.capture_backend ?? dash}</dd></div>
            <div><dt>{t.configuredBackend}</dt><dd>{windowInfo.capture_backend_configured ?? dash}</dd></div>
            <div><dt>{t.captureNote}</dt><dd>{windowInfo.capture_last_error ?? dash}</dd></div>
            <div><dt>{t.requestId}</dt><dd>{windowInfo.request_id ?? dash}</dd></div>
          </dl>
        </details>}
      </>}
      {tab === "dev" && <section className="debug-card debug-dev"><div className="debug-dev-cols">
        <div className="debug-dev-col">
          <h3>{t.template}</h3><p>{t.templateHint}</p>
          <div className="debug-dev-field">
            <input value={templateName} onChange={(event) => setTemplateName(event.target.value)} placeholder={t.templatePlaceholder} aria-label={t.templatePath} />
            <button type="button" className="primary" disabled={Boolean(busy) || !templateName.trim()} onClick={() => void request(t.testTemplateRequest, () => bridge.testTemplate(templateName.trim()))}>{t.testTemplate}</button>
          </div>
          {templateMatch && <div className="debug-dev-result"><span>{t.result}</span><b>{templateMatch.found ? t.matched : t.unmatched}</b><span>{t.confidence} {templateMatch.confidence?.toFixed(3) ?? dash}</span><code>{templateMatch.template ?? dash}</code></div>}
        </div>
        <div className="debug-dev-col">
          <h3>{t.input}</h3><p>{t.inputHint}{developerInputEnabled ? t.enabled : t.disabled}{zh ? "。" : "."}</p>
          <div className="debug-dev-buttons">
            <button type="button" disabled={Boolean(busy)} onClick={() => void sendInput(t.clickTest, { type: "click", x: 100, y: 100 })}>{t.testClick}</button>
            <button type="button" disabled={Boolean(busy)} onClick={() => void sendInput(t.keyTest, { type: "press", key: "esc" })}>{t.testEsc}</button>
          </div>
          {lastPlannedAction && <div className="debug-dev-result"><span>{t.lastAction}</span><code>{lastPlannedAction.action ?? dash}</code></div>}
        </div>
      </div></section>}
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
  updatePanel,
  onNotice,
  overlayState,
}: {
  language: Language;
  settings: Settings;
  setSettings: (value: Settings) => void;
  support: ReactNode;
  updatePanel?: ReactNode;
  onNotice: (message: string, error?: boolean, details?: string) => void;
  overlayState?: OverlayRuntimeState | null;
}) {
  const zh = language === "zh-CN";
  const t = translations[language].settings;
  const [settingsActionBusy, setSettingsActionBusy] = useState(false);
  const desktopAction = async (action: () => Promise<unknown>) => {
    if (settingsActionBusy) return;
    setSettingsActionBusy(true);
    try { await action(); } catch (error) { onNotice(zh ? "操作未完成" : "Action failed", true, asMessage(error)); }
    finally { setSettingsActionBusy(false); }
  };
  const updateApp = (patch: Partial<Settings["app"]>) => setSettings({ ...settings, app: { ...settings.app, ...patch } });
  const updateEngine = (patch: Partial<Settings["engine"]>) => setSettings({ ...settings, engine: { ...settings.engine, ...patch } });
  const updateWindow = (patch: Partial<Settings["game_window"]>) => setSettings({ ...settings, game_window: { ...settings.game_window, ...patch } });
  const updateCapture = (patch: Partial<Settings["capture"]>) => setSettings({ ...settings, capture: { ...settings.capture, ...patch } });
  const updateVision = (patch: Partial<Settings["vision"]>) => setSettings({ ...settings, vision: { ...settings.vision, ...patch } });
  const updateOverlay = (patch: Partial<Settings["overlay"]>) =>
    setSettings({ ...settings, overlay: { ...defaults.overlay, ...settings.overlay, ...patch } });
  const updateHotkeys = (patch: Partial<Settings["hotkeys"]>) =>
    setSettings({ ...settings, hotkeys: { ...DEFAULT_HOTKEYS, ...settings.hotkeys, ...patch } });
  const hotkeyConflict = overlayHotkeyConflict(settings.hotkeys);
  const [openGroup, setOpenGroup] = useState<string>(() => {
    try { return localStorage.getItem("iva.settings.openGroup") ?? "appearance"; } catch { return "appearance"; }
  });
  const [searchQuery, setSearchQuery] = useState("");
  const searchInputRef = useRef<HTMLInputElement>(null);
  const groupsRef = useRef<HTMLDivElement>(null);
  const toggleGroup = (id: string) => setOpenGroup((current) => {
    const next = current === id ? "" : id;
    try { localStorage.setItem("iva.settings.openGroup", next); } catch { /* ignore */ }
    return next;
  });
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "f") {
        event.preventDefault(); searchInputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    const rows = groupsRef.current?.querySelectorAll<HTMLElement>(".setting-row");
    if (!rows) return;
    const q = searchQuery.trim().toLowerCase();
    rows.forEach((row) => { row.hidden = !!q && !(row.textContent ?? "").toLowerCase().includes(q); });
  }, [searchQuery, openGroup]);
  const themeLabel = settings.app.theme === "light" ? t.light : settings.app.theme === "dark" ? t.dark : t.system;
  const overlayMode = settings.overlay?.mode ?? "sidebar";
  const overlayModeLabel = overlayMode === "off" ? t.overlayOff : overlayMode === "corner" ? t.overlayCorner : t.overlaySidebar;
  const captureLabel = settings.capture.backend === "auto" ? t.auto : settings.capture.backend === "wgc" ? t.windowCapture : settings.capture.backend.toUpperCase();
  const startupCount = [settings.app.launch_on_login, settings.app.launch_engine_on_start, settings.app.idv_login_auto_clean, settings.app.prevent_system_sleep, settings.app.prevent_display_sleep].filter(Boolean).length;
  const isGroupOpen = (id: string) => !!searchQuery.trim() || openGroup === id;
  return (
    <section className="settings-form">
      <section className="settings-section" aria-labelledby="settings-general-title">
        <h2 id="settings-general-title" className="settings-section-title">{zh ? "通用" : "General"}</h2>
        <div className="settings-search">
          <Icon name="search" />
          <input ref={searchInputRef} type="search" value={searchQuery} onChange={(event) => setSearchQuery(event.target.value)} placeholder={zh ? "搜索设置项，例如「主题」「快捷键」" : "Search settings, e.g. theme or shortcut"} aria-label={zh ? "搜索设置项" : "Search settings"} />
          <kbd>Ctrl F</kbd>
        </div>
        <div className="settings-groups" ref={groupsRef}>
          <CollapsibleSettingGroup id="appearance" icon="theme" title={zh ? "外观与语言" : "Appearance & language"} count={4} open={isGroupOpen("appearance")} onToggle={() => toggleGroup("appearance")} summary={`${themeLabel} · ${settings.app.language === "en-US" ? "English" : "简体中文"} · ${settings.app.ui_scale_percent}%`}>
            <SettingRow icon="theme" title={t.theme} description={zh ? "设置助手界面的外观" : "Choose the appearance of the assistant."} language={language}>
              <SettingSelect value={settings.app.theme} onValueChange={(value) => updateApp({ theme: value as Settings["app"]["theme"] })}>
                <option value="system">{t.system}</option><option value="light">{t.light}</option><option value="dark">{t.dark}</option>
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="language" title={t.language} description={zh ? "设置程序界面使用的语言" : "Choose the interface language."} language={language}>
              <SettingSelect value={settings.app.language} onValueChange={(value) => updateApp({ language: value as Language })}>
                <option value="zh-CN">简体中文</option><option value="en-US">English</option>
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="scale" title={zh ? "界面缩放" : "Interface scale"} description={zh ? "调整文字与控件的显示大小" : "Adjust the size of text and controls."} language={language}>
              <SettingSelect value={settings.app.ui_scale_percent} onValueChange={(value) => updateApp({ ui_scale_percent: Number(value) })}>{[75, 90, 100, 110, 125, 150].map((scale) => <option key={scale} value={scale}>{scale}%</option>)}</SettingSelect>
            </SettingRow>
            <SettingRow icon="window" title={zh ? "恢复窗口默认大小" : "Restore default window size"} description={zh ? "恢复助手窗口为 1280 × 840，不改变界面缩放" : "Restore the assistant to 1280 × 840 without changing interface scale."} language={language}>
              <Button size="sm" disabled={settingsActionBusy || !isTauri()} onClick={() => void desktopAction(bridge.resetWindowSize)}>{zh ? "恢复默认" : "Restore default"}</Button>
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="startup" icon="power" title={zh ? "启动与运行" : "Startup & runtime"} count={5} open={isGroupOpen("startup")} onToggle={() => toggleGroup("startup")} summary={zh ? `开机启动 ${settings.app.launch_on_login ? "开" : "关"} · 已启用 ${startupCount}/5` : `Launch at sign-in ${settings.app.launch_on_login ? "on" : "off"} · ${startupCount}/5 on`}>
            <SettingRow icon="power" title={zh ? "开机启动助手" : "Launch at sign-in"} description={zh ? "登录 Windows 后自动启动助手" : "Start the assistant when you sign in to Windows."} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.launch_on_login} onCheckedChange={(checked) => updateApp({ launch_on_login: checked })} />
            </SettingRow>
            <SettingRow icon="play" title={t.launch} description={zh ? "打开助手时自动启动自动化引擎" : "Start the automation engine when the assistant opens."} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.launch_engine_on_start} onCheckedChange={(checked) => updateApp({ launch_engine_on_start: checked })} />
            </SettingRow>
            <SettingRow icon="game" title={zh ? "自动清理残留的登录工具" : "Auto-clean leftover login tool"} description={zh ? "启动游戏前发现 IDV-LOGIN 仍在运行时，直接清理并启动，不再弹窗确认；关闭后每次启动都会先询问。" : "Clean up a running IDV-LOGIN and launch without asking; turn off to confirm each launch."} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.idv_login_auto_clean} onCheckedChange={(checked) => updateApp({ idv_login_auto_clean: checked })} />
            </SettingRow>
            <SettingRow icon="moon" title={t.preventSystemSleep} description={zh ? "助手打开期间阻止系统自动休眠" : "Prevent automatic system sleep while the assistant is open."} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.prevent_system_sleep} onCheckedChange={(checked) => updateApp({ prevent_system_sleep: checked })} />
            </SettingRow>
            <SettingRow icon="monitor" title={t.preventDisplaySleep} description={zh ? "助手打开期间保持屏幕亮起，阻止空闲自动锁屏" : "Keep the display awake and prevent idle locking while open."} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.prevent_display_sleep} onCheckedChange={(checked) => updateApp({ prevent_display_sleep: checked })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="shortcuts" icon="keyboard" title={zh ? "全局快捷键" : "Global shortcuts"} count={6} open={isGroupOpen("shortcuts")} onToggle={() => toggleGroup("shortcuts")} summary={`${settings.app.engine_hotkey} 启停 · ${settings.app.recognition_hotkey} 地图 · ${settings.app.floor_hotkey} 楼层`}>
            <p className="setting-group-hint">{t.globalHotkeysHint}</p>
            <SettingRow icon="keyboard" title={zh ? "启动 / 停止引擎快捷键" : "Start / stop engine shortcut"} description={zh ? "在任何窗口中使用此快捷键切换引擎状态" : "Toggle the engine from any window."} language={language}>
              <SettingSelect value={settings.app.engine_hotkey} onValueChange={(value) => updateApp({ engine_hotkey: value })}>{Array.from({ length: 12 }, (_, index) => `F${index + 1}`).map((key) => <option key={key} disabled={key === settings.app.recognition_hotkey || key === settings.app.floor_hotkey}>{key}</option>)}</SettingSelect>
            </SettingRow>
            <SettingRow icon="keyboard" title={zh ? "地图识别快捷键" : "Map recognition shortcut"} description={zh ? "仅在游戏前台响应，保留原按键，不切走游戏焦点。先在手记中选择赛季、难度与显示方式。" : "Works only while the game is foreground; preserves game input and focus. Select the season, difficulty and display in Journal first."} language={language}>
              <SettingSelect value={settings.app.recognition_hotkey} onValueChange={(value) => updateApp({ recognition_hotkey: value })}>{[..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", ...Array.from({ length: 12 }, (_, index) => `F${index + 1}`)].map((key) => <option key={key} disabled={key === settings.app.engine_hotkey || key === settings.app.floor_hotkey}>{key}</option>)}</SettingSelect>
            </SettingRow>
            <SettingRow icon="keyboard" title={zh ? "楼层切换快捷键" : "Floor switching shortcut"} description={zh ? "进入地图的全窗口预览后，在游戏或助手前台切换显示楼层，不操作游戏。" : "Cycle displayed floors in the full-window map preview while the game or assistant is foreground. Does not control the game."} language={language}>
              <SettingSelect value={settings.app.floor_hotkey} onValueChange={(value) => updateApp({ floor_hotkey: value })}>{[..."ABCDEFGHIJKLMNOPQRSTUVWXYZ", ...Array.from({ length: 12 }, (_, index) => `F${index + 1}`)].map((key) => <option key={key} disabled={key === settings.app.engine_hotkey || key === settings.app.recognition_hotkey}>{key}</option>)}</SettingSelect>
            </SettingRow>
            <SettingRow icon="keyboard" title={t.hotkeyStartLabel} description={t.hotkeyStartHint} language={language}>
              <Input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.start} value={settings.hotkeys?.start ?? DEFAULT_HOTKEYS.start} onChange={(event) => updateHotkeys({ start: event.target.value })} />
            </SettingRow>
            <SettingRow icon="keyboard" title={t.hotkeyStopLabel} description={t.hotkeyStopHint} language={language}>
              <Input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.stop} value={settings.hotkeys?.stop ?? DEFAULT_HOTKEYS.stop} onChange={(event) => updateHotkeys({ stop: event.target.value })} />
            </SettingRow>
            <SettingRow icon="window" title={t.hotkeyOverlayLabel} description={<>{t.hotkeyOverlayHint}{hotkeyConflict && <span className="setting-inline-note" role="alert">{t.hotkeyConflictWarning}</span>}</>} language={language}>
              <Input type="text" spellCheck={false} placeholder={DEFAULT_HOTKEYS.overlay_toggle} value={settings.hotkeys?.overlay_toggle ?? DEFAULT_HOTKEYS.overlay_toggle} onChange={(event) => updateHotkeys({ overlay_toggle: event.target.value })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="overlay" icon="monitor" title={zh ? "实时日志浮层" : "Live log overlay"} count={3} open={isGroupOpen("overlay")} onToggle={() => toggleGroup("overlay")} summary={`${overlayModeLabel} · ${(settings.overlay?.always_on_top ?? true) ? (zh ? "始终置顶" : "always on top") : (zh ? "不置顶" : "not on top")}`}>
            <SettingRow icon="journal" title={t.overlayModeLabel} description={<>{t.overlayModeHint}<span className="setting-inline-note">{t.overlayStateLabel}{zh ? "：" : ": "}{overlayStateText(overlayState, settings.overlay?.mode, t)}<br />{t.overlayManualPreviewHint}</span></>} language={language}>
              <SettingSelect value={overlayMode} onValueChange={(value) => {
                const mode = value as Settings["overlay"]["mode"];
                updateOverlay({ mode });
                void bridge.setOverlayMode(mode).catch((error) => onNotice(zh ? "实时日志依附设置失败" : "Live log overlay setting failed", true, asMessage(error)));
              }}>
                <option value="off">{t.overlayOff}</option><option value="sidebar">{t.overlaySidebar}</option><option value="corner">{t.overlayCorner}</option>
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="window" title={t.overlayInteractive} description={t.overlayInteractiveHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.overlay?.interactive ?? false} onCheckedChange={(checked) => updateOverlay({ interactive: checked })} />
            </SettingRow>
            <SettingRow icon="window" title={t.overlayAlwaysOnTop} description={t.overlayAlwaysOnTopHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.overlay?.always_on_top ?? true} onCheckedChange={(checked) => updateOverlay({ always_on_top: checked })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="window" icon="window" title={zh ? "游戏窗口" : "Game window"} count={6} open={isGroupOpen("window")} onToggle={() => toggleGroup("window")} summary={`${settings.game_window.resolution.replace("x", " × ")} · ${t.windowPositions[settings.game_window.position]} · ${settings.game_window.borderless_layout ? (zh ? "无边框" : "borderless") : (zh ? "窗口化" : "windowed")}`}>
            <SettingRow icon="resolution" title={t.windowResolution} description={zh ? "开启引擎时应用；普通桌面单独启动遵循当前窗口样式，桌面分身固定无边框 1920×1080" : "Apply when the engine is enabled. Standalone launches on the normal desktop honor borderless_layout; child sessions enforce borderless 1920×1080 for stability."} language={language}>
              <SettingSelect value={settings.game_window.resolution} onValueChange={(value) => updateWindow({ resolution: value as Settings["game_window"]["resolution"] })}>
                {["2560x1440", "1920x1080", "1600x900", "1280x720"].map((value) => <option key={value} value={value}>{value.replace("x", " × ")}</option>)}
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="position" title={t.windowPosition} description={zh ? "开启引擎时应用；普通桌面单独启动不改变位置，桌面分身固定无边框 1920×1080" : "Apply when the engine is enabled; normal desktop launch preserves placement, while child sessions enforce borderless 1920×1080."} language={language}>
              <SettingSelect value={settings.game_window.position} onValueChange={(value) => updateWindow({ position: value as Settings["game_window"]["position"] })}>
                {Object.entries(t.windowPositions).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="window" title={t.borderlessLayout} description={t.borderlessLayoutHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.game_window.borderless_layout} onCheckedChange={(checked) => updateWindow({ borderless_layout: checked })} />
            </SettingRow>
            <SettingRow icon="window" title={t.alwaysOnTop} description={t.alwaysOnTopHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.game_window.always_on_top} onCheckedChange={(checked) => updateWindow({ always_on_top: checked })} />
            </SettingRow>
            <SettingRow icon="play" title={t.focusGameOnStart} description={t.focusGameOnStartHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.game_window.focus_game_on_start ?? true} onCheckedChange={(checked) => updateWindow({ focus_game_on_start: checked })} />
            </SettingRow>
            <SettingRow icon="position" title={t.refocusGameWhenRunning} description={t.refocusGameWhenRunningHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.game_window.refocus_game_when_running ?? true} onCheckedChange={(checked) => updateWindow({ refocus_game_when_running: checked })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="capture" icon="camera" title={zh ? "捕捉与识别" : "Capture & recognition"} count={3} open={isGroupOpen("capture")} onToggle={() => toggleGroup("capture")} summary={`${captureLabel} · ${settings.engine.heartbeat_interval_seconds}s · ${settings.engine.memory_protection ? (zh ? "内存保护开" : "memory guard on") : (zh ? "内存保护关" : "memory guard off")}`}>
            <SettingRow icon="camera" title={t.captureBackend} description={zh ? "选择游戏画面的截图方式" : "Choose how game frames are captured."} language={language}>
              <SettingSelect value={settings.capture.backend} onValueChange={(value) => updateCapture({ backend: value })}>
                <option value="auto">{t.auto}</option><option value="wgc">{t.windowCapture}</option><option value="dxcam">DXcam</option><option value="mss">MSS</option>
              </SettingSelect>
            </SettingRow>
            <SettingRow icon="clock" title={t.heartbeat} description={zh ? "检测自动化引擎连接状态的时间间隔" : "Interval between engine connection checks."} language={language}>
              <NumberInput language={language} min="0.5" step="0.5" value={settings.engine.heartbeat_interval_seconds} onValue={(heartbeat_interval_seconds) => updateEngine({ heartbeat_interval_seconds })} />
            </SettingRow>
            <SettingRow icon="memory" title={t.memoryProtection} description={zh ? "自动检测电脑总内存占用，超过 90% 时清理未使用缓存，可能略微影响脚本速度" : "Monitor total system memory; above 90%, release unused caches. This may briefly slow automation."} language={language}>
              <Switch data-iva-control="switch" checked={settings.engine.memory_protection} onCheckedChange={(checked) => updateEngine({ memory_protection: checked })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="diagnostics" icon="logFolder" title={zh ? "数据与诊断" : "Data & diagnostics"} count={4} open={isGroupOpen("diagnostics")} onToggle={() => toggleGroup("diagnostics")} summary={`${zh ? "日志 7 天 · 截图 3 天" : "logs 7 days · shots 3 days"} · ${settings.debug.save_failure_screenshots ? (zh ? "失败留图开" : "failure frames on") : (zh ? "失败留图关" : "failure frames off")}`}>
            <SettingRow icon="screenshots" title={zh ? "任务失败时保存游戏画面" : "Save game frames on task failure"} description={zh ? "默认开启，仅保存 WGC 游戏窗口画面，最多 20 张、共 100 MiB。可能包含昵称或聊天，也可能早于失败；其他捕捉后端不自动留图。导出需另行选择。" : "On by default for WGC game-window frames, up to 20 images / 100 MiB. May include names or chat and predate the failure. Other backends do not save automatic images; export requires separate selection."} language={language}>
              <Switch data-iva-control="switch" checked={settings.debug.save_failure_screenshots} onCheckedChange={(checked) => setSettings({ ...settings, debug: { ...settings.debug, save_failure_screenshots: checked } })} />
            </SettingRow>
            <SettingRow icon="logFolder" title={zh ? "日志文件" : "Log files"} description={zh ? "完整运行日志保留 7 天，可打开目录查看" : "Full runtime logs are retained for 7 days. Open the folder to inspect them."} language={language}>
              <Button size="sm" disabled={settingsActionBusy} onClick={() => void desktopAction(() => bridge.openLogsDirectory())}>{zh ? "打开日志目录" : "Open logs folder"}</Button>
            </SettingRow>
            <SettingRow icon="screenshots" title={zh ? "截图文件" : "Screenshot files"} description={zh ? "识图、调试和失败截图保留 3 天；导出诊断包时可选择追加历史会话。" : "Recognition, debug and failure images are retained for 3 days. Historical sessions can be selected when exporting diagnostics."} language={language}>
              <Button size="sm" disabled={settingsActionBusy} onClick={() => void desktopAction(() => bridge.openScreenshotsDirectory())}>{zh ? "打开截图目录" : "Open screenshots folder"}</Button>
            </SettingRow>
            <SettingRow icon="threshold" title={t.threshold} description={zh ? "仅用于开发者模板诊断，不影响任务内的识别规则" : "Used for template diagnostics only; task recognition rules are unchanged."} language={language}>
              <NumberInput language={language} min="0" max="1" step="0.01" value={settings.vision.template_threshold} onValue={(template_threshold) => updateVision({ template_threshold })} />
            </SettingRow>
          </CollapsibleSettingGroup>
          <CollapsibleSettingGroup id="advanced" icon="code" title={zh ? "高级" : "Advanced"} count={4} open={isGroupOpen("advanced")} onToggle={() => toggleGroup("advanced")} summary={`${zh ? "窗口匹配" : "window match"} · ${settings.app.developer_mode ? (zh ? "开发者模式开" : "developer mode on") : (zh ? "开发者模式关" : "developer mode off")}`}>
            <SettingRow icon="search" title={t.titleKeywords} description={zh ? "用于查找游戏窗口，多个关键词用逗号分隔" : "Find the game window using comma-separated title keywords."} language={language}>
              <KeywordsInput value={settings.game_window.title_contains} onValue={(title_contains) => updateWindow({ title_contains })} placeholder="第五人格，Identity V" />
            </SettingRow>
            <SettingRow icon="process" title={t.processNames} description={zh ? "用于识别游戏进程，多个名称用逗号分隔" : "Identify game processes using comma-separated names."} language={language}>
              <KeywordsInput value={settings.game_window.process_names} onValue={(process_names) => updateWindow({ process_names })} placeholder="dwrg.exe，IdentityV.exe" />
            </SettingRow>
            <SettingRow icon="classes" title={t.classNames} description={zh ? "可选窗口类名；留空使用默认识别" : "Optional window classes. Leave empty for default detection."} language={language}>
              <KeywordsInput value={settings.game_window.class_names} onValue={(class_names) => updateWindow({ class_names })} />
            </SettingRow>
            <SettingRow icon="code" title={t.developerMode} description={t.developerModeHint} language={language}>
              <Switch data-iva-control="switch" checked={settings.app.developer_mode} onCheckedChange={(checked) => updateApp({ developer_mode: checked })} />
            </SettingRow>
          </CollapsibleSettingGroup>
        </div>
      </section>
      {updatePanel}
      <section className="settings-section" aria-labelledby="settings-backup-title">
        <h2 id="settings-backup-title" className="settings-section-title">{zh ? "备份与诊断" : "Backup & diagnostics"}</h2>
        {support}
      </section>
      <section className="settings-section" aria-labelledby="settings-about-title">
        <h2 id="settings-about-title" className="settings-section-title">{zh ? "关于" : "About"}</h2>
        <About language={language} />
      </section>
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
