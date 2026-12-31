(() => {
  const qs = new URLSearchParams(window.location.search);
  const TOKEN = qs.get("token") || "";

  // ── Theme Engine (3-state: auto / dark / light, FOUC-free with live OS tracking) ──
  const THEME_KEY = "misay.theme";
  const THEME_LABELS = {
    auto: "切换外观：跟随系统",
    dark: "切换外观：深色模式",
    light: "切换外观：浅色模式",
  };
  const sysDarkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function getThemePref() {
    try {
      const saved = localStorage.getItem(THEME_KEY);
      if (saved === "light" || saved === "dark") return saved;
    } catch {}
    return "auto";
  }

  function applyThemePref(pref, persist = false) {
    const mode = pref === "light" || pref === "dark" ? pref : "auto";
    const resolved = mode === "auto" ? (sysDarkQuery && sysDarkQuery.matches ? "dark" : "light") : mode;
    const root = document.documentElement;
    root.setAttribute("data-theme", resolved);
    root.setAttribute("data-theme-pref", mode);
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = mode === "auto" ? "light dark" : mode;
    const btn = document.getElementById("btn-theme-toggle");
    if (btn) {
      btn.title = THEME_LABELS[mode];
      btn.setAttribute("aria-label", THEME_LABELS[mode]);
    }
    if (persist) {
      try {
        if (mode === "auto") localStorage.removeItem(THEME_KEY);
        else localStorage.setItem(THEME_KEY, mode);
      } catch {}
    }
  }

  applyThemePref(getThemePref(), false);
  sysDarkQuery?.addEventListener?.("change", () => {
    if (getThemePref() === "auto") applyThemePref("auto", false);
  });

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    const cur = getThemePref();
    const next = cur === "auto" ? "dark" : (cur === "dark" ? "light" : "auto");
    applyThemePref(next, true);
  });

  // ── View Metadata & Plain-Language Labels ──
  const VIEW_META = {
    voice: {
      title: "语音控制",
      subtitle: "按住遥控器说话，声音直接进入电脑麦克风",
    },
    gestures: {
      title: "敲击与吹气",
      subtitle: "轻敲遥控器外壳 2～4 下，或对着顶部小孔轻轻吹口气，就能快速执行常用操作",
    },
    keys: {
      title: "按键与聚焦",
      subtitle: "自定义每个按键的快捷操作，并设置切换窗口时是否自动定位到输入框",
    },
    setup: {
      title: "连接向导",
      subtitle: "三步完成麦克风与蓝牙连接，不会影响你的网络和原有扬声器",
    },
  };

  const STATUS_TEXT = {
    starting: "正在启动",
    unconfigured: "尚未配置",
    scanning: "等待遥控器",
    connecting: "正在连接",
    connected: "已连接",
    recording: "正在收音",
    always_on: "一直开着",
    paused: "已暂停",
    error: "连接异常",
  };

  const MIC_MODE_COPY = {
    hold: {
      title: "按住说话",
      desc: "按住语音键说，松开即停",
    },
    toggle: {
      title: "按一下开关",
      desc: "按一下开始，再按一下停",
    },
    always_on: {
      title: "一直开着",
      desc: "连上随时说，适合开会听写",
    },
  };

  const MIC_MODE_ICONS = {
    hold: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3z"></path><path d="M19 11a7 7 0 0 1-14 0"></path><line x1="12" y1="18" x2="12" y2="21"></line></svg>',
    toggle: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="7" width="20" height="10" rx="5"></rect><circle cx="16" cy="12" r="2.8"></circle></svg>',
    always_on: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="2.5"></circle><path d="M8.5 8.5a5 5 0 0 0 0 7"></path><path d="M15.5 8.5a5 5 0 0 1 0 7"></path><path d="M5.5 5.5a9.2 9.2 0 0 0 0 13"></path><path d="M18.5 5.5a9.2 9.2 0 0 1 0 13"></path></svg>',
  };

  const BUTTON_LABELS = {
    "kbd:0x52": "方向 · 上",
    "kbd:0x51": "方向 · 下",
    "kbd:0x50": "方向 · 左",
    "kbd:0x4F": "方向 · 右",
    "kbd:0x28": "确认 (OK)",
    "kbd:0xF1": "返回键",
    "kbd:0x4A": "主页键",
    "kbd:0x65": "菜单键",
    "kbd:0x80": "音量 +",
    "kbd:0x81": "音量 −",
    "kbd:0x66": "电源键",
    "kbd:0x35": "TV / 直播键",
    "cc:0x0224": "返回（兼容键）",
    "cc:0x0223": "主页（兼容键）",
    "cc:0x00E9": "音量+（兼容键）",
    "cc:0x00EA": "音量−（兼容键）",
    "cc:0x00E2": "静音（兼容键）",
    "cc:0x00CD": "播放/暂停（兼容键）",
  };

  const BUTTON_GLYPHS = {
    "kbd:0x52": "↑",
    "kbd:0x51": "↓",
    "kbd:0x50": "←",
    "kbd:0x4F": "→",
    "kbd:0x28": "OK",
    "kbd:0xF1": "↩",
    "kbd:0x4A": "⌂",
    "kbd:0x65": "≡",
    "kbd:0x80": "+",
    "kbd:0x81": "−",
    "kbd:0x66": "PWR",
    "kbd:0x35": "TV",
    "cc:0x0224": "↩",
    "cc:0x0223": "⌂",
    "cc:0x00E9": "+",
    "cc:0x00EA": "−",
    "cc:0x00E2": "×",
    "cc:0x00CD": "▷",
  };
  const POWER_ICON_SVG = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18.36 6.64a9 9 0 1 1-12.73 0"></path><line x1="12" y1="2" x2="12" y2="12"></line></svg>';

  const ACTION_OPTIONS = [
    { label: "— 选择常用动作 —", keys: null, group: "" },
    { label: "禁用（无动作）", keys: [], group: "常用控制" },
    { label: "方向上", keys: ["up"], group: "常用控制" },
    { label: "方向下", keys: ["down"], group: "常用控制" },
    { label: "方向左", keys: ["left"], group: "常用控制" },
    { label: "方向右", keys: ["right"], group: "常用控制" },
    { label: "上一页 PageUp", keys: ["pageup"], group: "常用控制" },
    { label: "下一页 PageDown", keys: ["pagedown"], group: "常用控制" },
    { label: "回车 Enter", keys: ["enter"], group: "常用控制" },
    { label: "退出 Esc", keys: ["esc"], group: "常用控制" },
    { label: "退格删除 Backspace", keys: ["backspace"], group: "常用控制" },
    { label: "空格 Space", keys: ["space"], group: "常用控制" },
    { label: "右键菜单", keys: ["apps"], group: "常用控制" },
    { label: "播放 / 暂停", keys: ["play_pause"], group: "媒体与音量" },
    { label: "下一曲", keys: ["next_track"], group: "媒体与音量" },
    { label: "上一曲", keys: ["prev_track"], group: "媒体与音量" },
    { label: "音量 +", keys: ["vol_up"], group: "媒体与音量" },
    { label: "音量 −", keys: ["vol_down"], group: "媒体与音量" },
    { label: "静音", keys: ["vol_mute"], group: "媒体与音量" },
    { label: "智能切窗 (Alt+Tab)", keys: ["sticky:lalt+tab"], group: "窗口与聚焦" },
    { label: "常驻窗口列表 (Ctrl+Alt+Tab)", keys: ["lctrl", "lalt", "tab"], group: "窗口与聚焦" },
    { label: "任务视图 (Win+Tab)", keys: ["lwin", "tab"], group: "窗口与聚焦" },
    { label: "快速切回上一窗口 (Alt+Tab)", keys: ["lalt", "tab"], group: "窗口与聚焦" },
    { label: "切换输入框聚焦 / 失焦", keys: ["focus:toggle"], group: "窗口与聚焦" },
    { label: "聚焦当前窗口输入框", keys: ["focus:input"], group: "窗口与聚焦" },
    { label: "释放输入框焦点（方便方向键翻页）", keys: ["focus:blur"], group: "窗口与聚焦" },
    { label: "显示桌面 (Win+D)", keys: ["lwin", "d"], group: "系统与效率" },
    { label: "关闭标签 (Ctrl+W)", keys: ["lctrl", "w"], group: "系统与效率" },
    { label: "切换标签页 (Ctrl+Tab)", keys: ["lctrl", "tab"], group: "系统与效率" },
    { label: "复制 (Ctrl+C)", keys: ["lctrl", "c"], group: "系统与效率" },
    { label: "粘贴 (Ctrl+V)", keys: ["lctrl", "v"], group: "系统与效率" },
    { label: "撤销 (Ctrl+Z)", keys: ["lctrl", "z"], group: "系统与效率" },
    { label: "截图 (Win+Shift+S)", keys: ["lwin", "lshift", "s"], group: "系统与效率" },
    { label: "关闭 / 唤醒显示器（熄屏切换）", keys: ["system:display_sleep"], group: "系统与效率" },
    { label: "切换语义虚空鼠", keys: ["mouse:toggle"], group: "虚空鼠标" },
    { label: "虚空鼠 · 语义磁吸跳转", keys: ["mouse:semantic"], group: "虚空鼠标" },
    { label: "虚空鼠 · 四象限二分瞬移", keys: ["mouse:quad"], group: "虚空鼠标" },
    { label: "虚空鼠 · 惯性微调滑屏", keys: ["mouse:glide"], group: "虚空鼠标" },
    { label: "虚空鼠 · 循环切换图层", keys: ["mouse:cycle_layer"], group: "虚空鼠标" },
  ];

  const MAC_ACTION_OPTIONS = [
    { label: "— 选择常用动作 —", keys: null, group: "" },
    { label: "禁用（无动作）", keys: [], group: "常用控制" },
    { label: "方向上", keys: ["up"], group: "常用控制" },
    { label: "方向下", keys: ["down"], group: "常用控制" },
    { label: "方向左", keys: ["left"], group: "常用控制" },
    { label: "方向右", keys: ["right"], group: "常用控制" },
    { label: "上一页 PageUp", keys: ["pageup"], group: "常用控制" },
    { label: "下一页 PageDown", keys: ["pagedown"], group: "常用控制" },
    { label: "回车 Enter", keys: ["enter"], group: "常用控制" },
    { label: "退出 Esc", keys: ["esc"], group: "常用控制" },
    { label: "退格删除 Backspace", keys: ["backspace"], group: "常用控制" },
    { label: "空格 Space", keys: ["space"], group: "常用控制" },
    { label: "播放 / 暂停", keys: ["play_pause"], group: "媒体与音量" },
    { label: "下一曲", keys: ["next_track"], group: "媒体与音量" },
    { label: "上一曲", keys: ["prev_track"], group: "媒体与音量" },
    { label: "音量 +", keys: ["vol_up"], group: "媒体与音量" },
    { label: "音量 −", keys: ["vol_down"], group: "媒体与音量" },
    { label: "静音", keys: ["vol_mute"], group: "媒体与音量" },
    { label: "智能切应用 (⌘+Tab)", keys: ["sticky:lcmd+tab"], group: "窗口与聚焦" },
    { label: "快速切换应用 (⌘+Tab)", keys: ["lcmd", "tab"], group: "窗口与聚焦" },
    { label: "同应用切窗口 (⌘+`)", keys: ["lcmd", "grave"], group: "窗口与聚焦" },
    { label: "调度中心 (⌃+↑)", keys: ["lctrl", "up"], group: "窗口与聚焦" },
    { label: "切换输入框聚焦 / 失焦", keys: ["focus:toggle"], group: "窗口与聚焦" },
    { label: "聚焦当前窗口输入框", keys: ["focus:input"], group: "窗口与聚焦" },
    { label: "释放输入框焦点（方便方向键翻页）", keys: ["focus:blur"], group: "窗口与聚焦" },
    { label: "关闭标签 (⌘+W)", keys: ["lcmd", "w"], group: "系统与效率" },
    { label: "复制 (⌘+C)", keys: ["lcmd", "c"], group: "系统与效率" },
    { label: "粘贴 (⌘+V)", keys: ["lcmd", "v"], group: "系统与效率" },
    { label: "撤销 (⌘+Z)", keys: ["lcmd", "z"], group: "系统与效率" },
    { label: "截图 (⌘+⇧+4)", keys: ["lcmd", "lshift", "4"], group: "系统与效率" },
    { label: "关闭 / 唤醒显示器（熄屏切换）", keys: ["system:display_sleep"], group: "系统与效率" },
    { label: "切换语义虚空鼠", keys: ["mouse:toggle"], group: "虚空鼠标" },
    { label: "虚空鼠 · 语义磁吸跳转", keys: ["mouse:semantic"], group: "虚空鼠标" },
    { label: "虚空鼠 · 四象限二分瞬移", keys: ["mouse:quad"], group: "虚空鼠标" },
    { label: "虚空鼠 · 惯性微调滑屏", keys: ["mouse:glide"], group: "虚空鼠标" },
    { label: "虚空鼠 · 循环切换图层", keys: ["mouse:cycle_layer"], group: "虚空鼠标" },
  ];

  const KEY_DISPLAY = {
    lctrl: "Ctrl",
    rctrl: "RCtrl",
    ctrl: "Ctrl",
    lalt: "Alt",
    ralt: "右Alt",
    alt: "Alt",
    lopt: "⌥",
    ropt: "右⌥",
    opt: "⌥",
    lshift: "Shift",
    rshift: "RShift",
    shift: "Shift",
    lwin: "Win",
    rwin: "RWin",
    win: "Win",
    lcmd: "⌘",
    rcmd: "R⌘",
    cmd: "⌘",
    fn: "fn",
    up: "↑",
    down: "↓",
    left: "←",
    right: "→",
    enter: "Enter",
    esc: "Esc",
    tab: "Tab",
    space: "Space",
    backspace: "⌫",
    delete: "Del",
    pageup: "PgUp",
    pagedown: "PgDn",
    home: "Home",
    end: "End",
    equal: "=",
    minus: "−",
    grave: "`",
    apps: "菜单",
    vol_up: "音量+",
    vol_down: "音量−",
    vol_mute: "静音",
    "sticky:lalt+tab": "智能切窗 Alt+Tab",
    "sticky:lctrl+tab": "智能切标签 Ctrl+Tab",
    "sticky:lcmd+tab": "智能切应用 ⌘+Tab",
    "focus:toggle": "聚焦 / 失焦",
    "focus:input": "聚焦输入框",
    "focus:blur": "释放焦点",
    "system:display_sleep": "熄屏 / 亮屏",
    "mouse:toggle": "切换虚空鼠",
    "mouse:semantic": "虚空鼠·磁吸",
    "mouse:quad": "虚空鼠·二分",
    "mouse:glide": "虚空鼠·微调",
    "mouse:cycle_layer": "虚空鼠·切层",
    play_pause: "播放/暂停",
    next_track: "下一曲",
    prev_track: "上一曲",
  };

  const AG_GESTURE_ORDER = ["double_tap", "triple_tap", "quad_tap", "blow"];
  const AG_PLAIN_META = {
    double_tap: { label: "轻敲两下", desc: "轻敲外壳 2 下", glyph: "2敲" },
    triple_tap: { label: "轻敲三下", desc: "轻敲外壳 3 下", glyph: "3敲" },
    quad_tap: { label: "轻敲四下", desc: "轻敲外壳 4 下", glyph: "4敲" },
    blow: { label: "吹一口气", desc: "对着顶部小孔轻吹", glyph: "吹" },
  };
  const DP_GESTURE_ORDER = ["doppler_swipe_left", "doppler_swipe_right", "doppler_push", "doppler_pull"];
  const DP_PLAIN_META = {
    doppler_swipe_left: { label: "右→左挥手", desc: "右载波先于左载波偏移", glyph: "←" },
    doppler_swipe_right: { label: "左→右挥手", desc: "左载波先于右载波偏移", glyph: "→" },
    doppler_push: { label: "前推靠近", desc: "双声道正频偏 (+Δf)", glyph: "推" },
    doppler_pull: { label: "后拉远离", desc: "双声道负频偏 (−Δf)", glyph: "拉" },
  };

  const AVATAR_COLORS = ["#5C6B73", "#4A7C59", "#7F6A93", "#B07156", "#3E6B89", "#8A6F4E"];

  function isMacPlatform() {
    return appState?.platform === "darwin";
  }

  function getActionOptions() {
    return isMacPlatform() ? MAC_ACTION_OPTIONS : ACTION_OPTIONS;
  }

  function codeToMisayKey(code) {
    const isMac = isMacPlatform();
    const fixed = {
      ControlLeft: "lctrl",
      ControlRight: "rctrl",
      AltLeft: isMac ? "lopt" : "lalt",
      AltRight: isMac ? "ropt" : "ralt",
      ShiftLeft: "lshift",
      ShiftRight: "rshift",
      MetaLeft: isMac ? "lcmd" : "lwin",
      MetaRight: isMac ? "rcmd" : "rwin",
      Fn: "fn",
      ArrowUp: "up",
      ArrowDown: "down",
      ArrowLeft: "left",
      ArrowRight: "right",
      Enter: "enter",
      NumpadEnter: "enter",
      Escape: "esc",
      Tab: "tab",
      Space: "space",
      Backspace: "backspace",
      Delete: "delete",
      Insert: "insert",
      Home: "home",
      End: "end",
      PageUp: "pageup",
      PageDown: "pagedown",
      ContextMenu: "apps",
      CapsLock: "capslock",
      NumLock: "numlock",
      Pause: "pause",
      PrintScreen: "printscreen",
      Comma: "comma",
      Period: "period",
      Minus: "minus",
      Equal: "equal",
      BracketLeft: "lbracket",
      BracketRight: "rbracket",
      Slash: "slash",
      Backslash: "backslash",
      Semicolon: "semicolon",
      Quote: "quote",
      Backquote: "grave",
    };
    if (fixed[code]) return fixed[code];
    if (/^Key[A-Z]$/.test(code)) return code.slice(3).toLowerCase();
    if (/^Digit[0-9]$/.test(code)) return code.slice(5);
    if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code.toLowerCase();
    return null;
  }

  const esc = (s) => (window.CSS && CSS.escape ? CSS.escape(s) : String(s).replace(/["\\]/g, "\\$&"));
  const reducedMotion = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  function hashColor(name) {
    let h = 0;
    const str = String(name || "A");
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) | 0;
    return AVATAR_COLORS[Math.abs(h) % AVATAR_COLORS.length];
  }

  function displayKeyName(k) {
    if (isMacPlatform()) {
      if (k === "ralt") return "右⌥";
      if (k === "lalt") return "⌥";
      if (k === "lwin") return "⌘";
      if (k === "rwin") return "R⌘";
    }
    if (KEY_DISPLAY[k]) return KEY_DISPLAY[k];
    if (k.startsWith("sticky:")) {
      return k.slice(7).split("+").map((p) => displayKeyName(p)).join("+");
    }
    return k.toUpperCase();
  }

  function formatKeysPlain(keys) {
    if (!keys || !keys.length) return "未设置";
    return keys
      .map((k) => {
        if (k.startsWith("sticky:")) return displayKeyName(k);
        return displayKeyName(k);
      })
      .join(" + ");
  }

  function populateGroupedSelect(sel, options, selectedKeys) {
    const groups = new Map();
    const ungrouped = [];
    options.forEach((opt, i) => {
      const o = document.createElement("option");
      o.value = String(i);
      o.textContent = opt.label;
      if (
        Array.isArray(opt.keys) &&
        Array.isArray(selectedKeys) &&
        opt.keys.length === selectedKeys.length &&
        opt.keys.every((k, idx) => k === selectedKeys[idx])
      ) {
        o.selected = true;
      }
      if (opt.group) {
        if (!groups.has(opt.group)) {
          const og = document.createElement("optgroup");
          og.label = opt.group;
          groups.set(opt.group, og);
        }
        groups.get(opt.group).appendChild(o);
      } else {
        ungrouped.push(o);
      }
    });
    ungrouped.forEach((o) => sel.appendChild(o));
    groups.forEach((og) => sel.appendChild(og));
  }

  // ── App State ──
  let appState = null;
  let activeRoute = "voice";
  let activeKeysSubtab = "map";
  let extendedKeysOpen = false;
  let recordingTarget = null;
  let recordedCombo = [];
  let customDraftKeys = [];
  let lastRawToken = null;
  let pendingConfirm = null;
  let activeEventSource = null;
  let reconnectTimer = null;
  let reconnectDelayMs = 1000;
  let userPickedStep = false;
  let expandedStep = 1;
  let stepDoneSnapshot = { 1: false, 2: false, 3: false };
  let lastFocusRulesJson = "";
  let lastAcousticCfgJson = "";
  let lastDopplerCfgJson = "";
  let lastDopplerDevicesJson = "";
  let dopplerSweeping = false;
  let windowsLoadedOnce = false;
  const agFlashTimers = {};
  const dpFlashTimers = {};

  // Live telemetry ring buffers for Canvas visualizers
  let currentVuLevel = 0;
  let vuPeakHold = 0;
  let vuPeakHoldTime = 0;
  let lastVuTextPaint = 0;
  let testToneStartMs = 0;
  const VU_WAVE_LEN = 96;
  const vuWaveBuf = new Float32Array(VU_WAVE_LEN);
  const AG_WAVE_LEN = 64;
  const agTapBuf = new Float32Array(AG_WAVE_LEN);
  const agBlowBuf = new Float32Array(AG_WAVE_LEN);
  const dpLeftUpBuf = new Float32Array(AG_WAVE_LEN);
  const dpLeftDnBuf = new Float32Array(AG_WAVE_LEN);
  const dpRightUpBuf = new Float32Array(AG_WAVE_LEN);
  const dpRightDnBuf = new Float32Array(AG_WAVE_LEN);
  let lastTapLevel = 0;
  let lastBlowLevel = 0;
  let lastDpLeftUp = 0;
  let lastDpLeftDn = 0;
  let lastDpRightUp = 0;
  let lastDpRightDn = 0;
  let lastRafDraw = 0;

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      ...opts,
      headers: {
        "X-Misay-Token": TOKEN,
        ...(opts.body ? { "Content-Type": "application/json" } : {}),
        ...(opts.headers || {}),
      },
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || data.message || `HTTP ${res.status}`);
    return data;
  }

  function showToast(message) {
    const region = document.getElementById("toast-region");
    const live = document.getElementById("toast-live");
    if (live) live.textContent = message;
    const el = document.createElement("div");
    el.className = "toast";
    const span = document.createElement("span");
    span.textContent = message;
    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-close";
    closeBtn.setAttribute("aria-label", "关闭通知");
    closeBtn.textContent = "×";
    closeBtn.addEventListener("click", () => el.remove());
    el.append(span, closeBtn);
    region.appendChild(el);
    let timer = setTimeout(() => {
      if (el.isConnected && !el.contains(document.activeElement)) el.remove();
    }, 4200);
    el.addEventListener("pointerenter", () => clearTimeout(timer));
    el.addEventListener("pointerleave", () => {
      timer = setTimeout(() => {
        if (el.isConnected && !el.contains(document.activeElement)) el.remove();
      }, 2200);
    });
  }

  function askConfirm(title, desc, okLabel = "确认") {
    const dlg = document.getElementById("confirm-dialog");
    document.getElementById("confirm-title").textContent = title;
    document.getElementById("confirm-desc").textContent = desc;
    document.getElementById("confirm-ok-btn").textContent = okLabel;
    return new Promise((resolve) => {
      pendingConfirm = resolve;
      dlg.showModal();
    });
  }

  document.getElementById("confirm-dialog").addEventListener("close", (e) => {
    const dlg = e.currentTarget;
    const confirmed = dlg.returnValue === "confirm";
    dlg.returnValue = "";
    if (pendingConfirm) {
      const fn = pendingConfirm;
      pendingConfirm = null;
      fn(confirmed);
    }
  });

  // ── Sticky Header Border Observer ──
  const sentinel = document.getElementById("scroll-sentinel");
  const pageHeader = document.getElementById("page-header");
  if (sentinel && pageHeader && "IntersectionObserver" in window) {
    new IntersectionObserver(
      (entries) => {
        pageHeader.classList.toggle("is-stuck", !entries[0].isIntersecting);
      },
      { root: document.getElementById("main-scroll"), threshold: 0 }
    ).observe(sentinel);
  }

  // ── Range Slider Progress Sync & Double-Click Reset ──
  function syncSliderPct(el) {
    if (!el) return;
    const min = Number(el.min || 0);
    const max = Number(el.max || 100);
    const val = Number(el.value || min);
    const pct = max > min ? Math.max(0, Math.min(100, ((val - min) / (max - min)) * 100)) : 0;
    el.style.setProperty("--pct", `${pct.toFixed(2)}%`);
  }

  document.querySelectorAll('input[type="range"]').forEach((slider) => {
    syncSliderPct(slider);
    slider.addEventListener("input", () => syncSliderPct(slider));
    slider.addEventListener("dblclick", () => {
      if (slider.dataset.default === undefined) return;
      slider.value = slider.dataset.default;
      syncSliderPct(slider);
      slider.dispatchEvent(new Event("input", { bubbles: true }));
      slider.dispatchEvent(new Event("change", { bubbles: true }));
    });
  });

  // ── Build 32-segment LED Bar ──
  const ledStrip = document.getElementById("led-strip");
  const ledSegs = [];
  if (ledStrip) {
    for (let i = 0; i < 32; i++) {
      const seg = document.createElement("span");
      seg.className = "led-seg";
      ledStrip.appendChild(seg);
      ledSegs.push(seg);
    }
  }

  function resizeCanvasHiDpi(canvas) {
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return null;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const targetW = Math.round(rect.width * dpr);
    const targetH = Math.round(rect.height * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return null;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

  function readCssVar(name, fallback) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  }

  function renderDockMeter(now, signalColor, mutedColor) {
    const canvas = document.getElementById("dock-vu-canvas");
    const info = resizeCanvasHiDpi(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    ctx.clearRect(0, 0, w, h);
    const bars = 16;
    const gap = 3;
    const bw = (w - gap * (bars - 1)) / bars;
    const isTone = testToneStartMs > 0 && (now - testToneStartMs) < 1000;
    const lvl = isTone ? Math.max(currentVuLevel, 0.55 + 0.35 * Math.sin((now - testToneStartMs) / 55)) : currentVuLevel;
    const active = lvl > 0.015;
    for (let i = 0; i < bars; i++) {
      const idx = Math.min(VU_WAVE_LEN - 1, Math.floor((i / bars) * 28));
      const v = isTone ? Math.max(0.25, lvl * (0.45 + 0.55 * Math.sin(now / 80 + i * 0.55))) : Math.max(lvl * 0.8, vuWaveBuf[VU_WAVE_LEN - 1 - idx]);
      const bh = Math.max(2, Math.min(h - 2, (active ? (0.15 + v * 0.85) : 0.14) * h));
      ctx.fillStyle = active ? signalColor : mutedColor;
      ctx.globalAlpha = active ? 0.92 : 0.28;
      ctx.fillRect(Math.round(i * (bw + gap)), Math.round((h - bh) / 2), Math.max(2, Math.round(bw)), Math.round(bh));
    }
    ctx.globalAlpha = 1;
  }

  function renderVoiceMeter(now, signalColor, mutedColor, borderColor) {
    const canvas = document.getElementById("vu-wave-canvas");
    const info = resizeCanvasHiDpi(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    ctx.clearRect(0, 0, w, h);

    const midY = Math.round(h / 2) + 0.5;
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(w, midY);
    ctx.stroke();
    ctx.setLineDash([]);

    const step = w / VU_WAVE_LEN;
    const barW = Math.max(2, step - 1.5);
    const isTone = testToneStartMs > 0 && (now - testToneStartMs) < 1000;
    const toneT = isTone ? (now - testToneStartMs) / 1000 : -1;

    for (let i = 0; i < VU_WAVE_LEN; i++) {
      const val = isTone
        ? Math.max(0.08, 0.55 * Math.sin((i / VU_WAVE_LEN) * Math.PI * 5 + now / 70) * 0.5 + 0.45)
        : vuWaveBuf[i];
      const clamped = Math.max(0.03, Math.min(1, val));
      const bh = Math.max(2, clamped * (h - 8));
      const x = i * step;
      const y = (h - bh) / 2;
      if (clamped > 0.05 || isTone) {
        ctx.fillStyle = signalColor;
        ctx.globalAlpha = 0.45 + clamped * 0.55;
      } else {
        ctx.fillStyle = mutedColor;
        ctx.globalAlpha = 0.30;
      }
      ctx.fillRect(x, y, barW, bh);
    }
    ctx.globalAlpha = 1;

    if (isTone) {
      const sweepX = toneT * (w + 60) - 30;
      const grad = ctx.createLinearGradient(sweepX - 28, 0, sweepX + 28, 0);
      grad.addColorStop(0, "rgba(255,106,19,0)");
      grad.addColorStop(0.5, "rgba(255,106,19,0.38)");
      grad.addColorStop(1, "rgba(255,106,19,0)");
      ctx.fillStyle = grad;
      ctx.fillRect(sweepX - 28, 0, 56, h);
    }

    // 32-segment LED Peak-Hold bar
    const effLvl = isTone ? Math.sin(toneT * Math.PI) * 0.80 : currentVuLevel;
    if (effLvl > vuPeakHold) {
      vuPeakHold = effLvl;
      vuPeakHoldTime = now;
    } else if (now - vuPeakHoldTime > 1200) {
      vuPeakHold = Math.max(effLvl, vuPeakHold - 0.02);
    }
    const litCount = Math.round(Math.min(1, effLvl) * 32);
    const peakIdx = vuPeakHold > 0.03 ? Math.min(31, Math.round(vuPeakHold * 32) - 1) : -1;
    for (let i = 0; i < ledSegs.length; i++) {
      const seg = ledSegs[i];
      if (i < litCount) {
        seg.className = i >= 29 ? "led-seg is-on-hi" : (i >= 22 ? "led-seg is-on-mid" : "led-seg is-on-low");
      } else if (i === peakIdx) {
        seg.className = "led-seg is-peak";
      } else {
        seg.className = "led-seg";
      }
    }
  }

  function renderGestureWave(canvasId, buf, mode, signalColor, mutedColor) {
    const canvas = document.getElementById(canvasId);
    const info = resizeCanvasHiDpi(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    ctx.clearRect(0, 0, w, h);

    const sens = Number(appState?.config?.acoustic_gestures?.sensitivity ?? 1.0);
    // Higher sensitivity -> lower threshold line on screen
    const threshNorm = Math.max(0.22, Math.min(0.84, 0.92 - (sens - 0.5) * 0.58));
    const threshY = Math.round((1 - threshNorm) * (h - 6) + 3) + 0.5;

    ctx.strokeStyle = signalColor;
    ctx.globalAlpha = 0.55;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(0, threshY);
    ctx.lineTo(w, threshY);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;

    if (mode === "bars") {
      const step = w / buf.length;
      const bw = Math.max(2, step - 1.5);
      for (let i = 0; i < buf.length; i++) {
        const v = Math.max(0.04, Math.min(1, buf[i]));
        const bh = Math.max(2, v * (h - 6));
        ctx.fillStyle = v >= threshNorm ? signalColor : mutedColor;
        ctx.globalAlpha = v >= threshNorm ? 0.95 : 0.42;
        ctx.fillRect(i * step, h - bh - 2, bw, bh);
      }
      ctx.globalAlpha = 1;
    } else {
      ctx.beginPath();
      ctx.moveTo(0, h - 2);
      for (let i = 0; i < buf.length; i++) {
        const v = Math.max(0.02, Math.min(1, buf[i]));
        const x = (i / (buf.length - 1)) * w;
        const y = h - 2 - v * (h - 6);
        ctx.lineTo(x, y);
      }
      ctx.lineTo(w, h - 2);
      ctx.closePath();
      ctx.fillStyle = signalColor;
      ctx.globalAlpha = 0.16;
      ctx.fill();

      ctx.beginPath();
      for (let i = 0; i < buf.length; i++) {
        const v = Math.max(0.02, Math.min(1, buf[i]));
        const x = (i / (buf.length - 1)) * w;
        const y = h - 2 - v * (h - 6);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.strokeStyle = signalColor;
      ctx.globalAlpha = 0.85;
      ctx.lineWidth = 1.6;
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
  }

  function renderDopplerWave(canvasId, upBuf, dnBuf, signalColor, mutedColor, borderColor) {
    const canvas = document.getElementById(canvasId);
    const info = resizeCanvasHiDpi(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    ctx.clearRect(0, 0, w, h);

    const midY = Math.round(h / 2) + 0.5;
    ctx.strokeStyle = borderColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, midY);
    ctx.lineTo(w, midY);
    ctx.stroke();

    const step = w / upBuf.length;
    const bw = Math.max(2, step - 1.5);
    const halfH = Math.max(4, h / 2 - 3);
    for (let i = 0; i < upBuf.length; i++) {
      const up = Math.max(0, Math.min(1, upBuf[i]));
      const dn = Math.max(0, Math.min(1, dnBuf[i]));
      if (up > 0.02) {
        const bh = Math.max(2, up * halfH);
        ctx.fillStyle = signalColor;
        ctx.globalAlpha = up >= 0.30 ? 0.95 : 0.45;
        ctx.fillRect(i * step, midY - bh, bw, bh);
      }
      if (dn > 0.02) {
        const bh = Math.max(2, dn * halfH);
        ctx.fillStyle = mutedColor;
        ctx.globalAlpha = dn >= 0.30 ? 0.90 : 0.40;
        ctx.fillRect(i * step, midY + 1, bw, bh);
      }
    }
    ctx.globalAlpha = 1;
  }

  function startMeterLoop() {
    function tick(now) {
      requestAnimationFrame(tick);
      if (document.hidden) return;
      const dpQuiet = lastDpLeftUp < 0.01 && lastDpLeftDn < 0.01 && lastDpRightUp < 0.01 && lastDpRightDn < 0.01;
      const minGap = reducedMotion() ? 66 : (currentVuLevel < 0.006 && lastTapLevel < 0.01 && lastBlowLevel < 0.01 && dpQuiet && testToneStartMs === 0 ? 55 : 22);
      if (now - lastRafDraw < minGap) return;
      lastRafDraw = now;

      // Shift rolling buffers gently
      vuWaveBuf.copyWithin(0, 1);
      vuWaveBuf[VU_WAVE_LEN - 1] = currentVuLevel;
      agTapBuf.copyWithin(0, 1);
      agTapBuf[AG_WAVE_LEN - 1] = lastTapLevel;
      lastTapLevel *= 0.88;
      agBlowBuf.copyWithin(0, 1);
      agBlowBuf[AG_WAVE_LEN - 1] = lastBlowLevel;
      lastBlowLevel *= 0.90;
      dpLeftUpBuf.copyWithin(0, 1);
      dpLeftUpBuf[AG_WAVE_LEN - 1] = lastDpLeftUp;
      lastDpLeftUp *= 0.84;
      dpLeftDnBuf.copyWithin(0, 1);
      dpLeftDnBuf[AG_WAVE_LEN - 1] = lastDpLeftDn;
      lastDpLeftDn *= 0.84;
      dpRightUpBuf.copyWithin(0, 1);
      dpRightUpBuf[AG_WAVE_LEN - 1] = lastDpRightUp;
      lastDpRightUp *= 0.84;
      dpRightDnBuf.copyWithin(0, 1);
      dpRightDnBuf[AG_WAVE_LEN - 1] = lastDpRightDn;
      lastDpRightDn *= 0.84;

      const signalColor = readCssVar("--signal", "#FF6A13");
      const mutedColor = readCssVar("--text-3", "#6B675E");
      const borderColor = readCssVar("--border-strong", "rgba(128,128,128,0.22)");

      renderDockMeter(now, signalColor, mutedColor);
      if (activeRoute === "voice") {
        renderVoiceMeter(now, signalColor, mutedColor, borderColor);
      } else if (activeRoute === "gestures") {
        renderGestureWave("ag-wave-tap", agTapBuf, "bars", signalColor, mutedColor);
        renderGestureWave("ag-wave-blow", agBlowBuf, "area", signalColor, mutedColor);
        renderDopplerWave("dp-wave-left", dpLeftUpBuf, dpLeftDnBuf, signalColor, "#3B82F6", borderColor);
        renderDopplerWave("dp-wave-right", dpRightUpBuf, dpRightDnBuf, signalColor, "#3B82F6", borderColor);
      }

      if (testToneStartMs > 0 && now - testToneStartMs >= 1000) {
        testToneStartMs = 0;
        document.getElementById("btn-test-tone")?.classList.remove("is-playing-tone");
      }
    }
    requestAnimationFrame(tick);
  }

  // ── Navigation Router (4 top views + keys sub-tabs, preserves ?token=) ──
  const primaryTabs = Array.from(document.querySelectorAll('.nav-list [role="tab"]'));

  function syncUrlTab(route) {
    try {
      const nextQs = new URLSearchParams(window.location.search);
      nextQs.set("tab", route);
      window.history.replaceState(null, "", `${window.location.pathname}?${nextQs.toString()}`);
    } catch {}
  }

  function selectSubtab(key) {
    activeKeysSubtab = key === "focus" ? "focus" : (key === "airmouse" ? "airmouse" : "map");
    const subMapBtn = document.getElementById("subtab-map");
    const subFocusBtn = document.getElementById("subtab-focus");
    const subAmBtn = document.getElementById("subtab-airmouse");
    const subMapPanel = document.getElementById("subpanel-mappings");
    const subFocusPanel = document.getElementById("subpanel-focus");
    const subAmPanel = document.getElementById("subpanel-airmouse");
    const isMap = activeKeysSubtab === "map";
    const isFocus = activeKeysSubtab === "focus";
    const isAm = activeKeysSubtab === "airmouse";
    if (subMapBtn) subMapBtn.setAttribute("aria-selected", String(isMap));
    if (subFocusBtn) subFocusBtn.setAttribute("aria-selected", String(isFocus));
    if (subAmBtn) subAmBtn.setAttribute("aria-selected", String(isAm));
    if (subMapPanel) subMapPanel.hidden = !isMap;
    if (subFocusPanel) subFocusPanel.hidden = !isFocus;
    if (subAmPanel) subAmPanel.hidden = !isAm;
    if (isFocus && !windowsLoadedOnce && appState) {
      windowsLoadedOnce = true;
      refreshOpenWindows().catch(() => {});
    }
    if (isAm && appState) {
      renderAirMouse();
    }
  }

  function selectTab(tabEl, focusTab = false, updateUrl = true) {
    if (!tabEl) return;
    const route = tabEl.dataset.route || "voice";
    activeRoute = route;
    for (const t of primaryTabs) {
      const active = t === tabEl;
      t.setAttribute("aria-selected", String(active));
      t.setAttribute("tabindex", active ? "0" : "-1");
      const panel = document.getElementById(t.dataset.panel);
      if (panel) panel.hidden = !active;
    }
    const meta = VIEW_META[route] || VIEW_META.voice;
    const vt = document.getElementById("view-title");
    const vs = document.getElementById("view-subtitle");
    if (vt) vt.textContent = meta.title;
    if (vs) vs.textContent = meta.subtitle;

    const headerKeys = document.getElementById("header-keys-actions");
    if (headerKeys) headerKeys.hidden = route !== "keys";

    const scroller = document.getElementById("main-scroll");
    if (scroller) scroller.scrollTop = 0;

    if (updateUrl) syncUrlTab(route);
    if (focusTab) tabEl.focus();
    if (route === "keys" && activeKeysSubtab === "focus" && !windowsLoadedOnce && appState) {
      windowsLoadedOnce = true;
      refreshOpenWindows().catch(() => {});
    }
  }

  primaryTabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" || e.key === "ArrowRight") {
        e.preventDefault();
        selectTab(primaryTabs[(idx + 1) % primaryTabs.length], true);
      } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
        e.preventDefault();
        selectTab(primaryTabs[(idx - 1 + primaryTabs.length) % primaryTabs.length], true);
      }
    });
  });

  document.getElementById("subtab-map")?.addEventListener("click", () => selectSubtab("map"));
  document.getElementById("subtab-focus")?.addEventListener("click", () => selectSubtab("focus"));
  document.getElementById("subtab-airmouse")?.addEventListener("click", () => selectSubtab("airmouse"));

  // Stepper expand/collapse
  function setExpandedStep(stepNum, manual = false) {
    expandedStep = stepNum;
    if (manual) userPickedStep = true;
    for (let i = 1; i <= 3; i++) {
      const card = document.getElementById(`wizard-card-${i}`);
      const body = document.getElementById(`wiz-body-${i}`);
      const headBtn = card?.querySelector("[data-toggle-step]");
      const pill = document.getElementById(`stepper-${i}`);
      const isOpen = i === stepNum;
      if (card) card.setAttribute("data-expanded", String(isOpen));
      if (body) body.hidden = !isOpen;
      if (headBtn) headBtn.setAttribute("aria-expanded", String(isOpen));
      if (pill) {
        if (isOpen) pill.setAttribute("aria-current", "step");
        else pill.removeAttribute("aria-current");
      }
    }
  }

  document.querySelectorAll("[data-step]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const n = Number(btn.dataset.step);
      setExpandedStep(n, true);
      document.getElementById(`wizard-card-${n}`)?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  document.querySelectorAll("[data-toggle-step]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const n = Number(btn.dataset.toggleStep);
      const card = document.getElementById(`wizard-card-${n}`);
      const isOpen = card?.getAttribute("data-expanded") === "true";
      if (isOpen) {
        card.setAttribute("data-expanded", "false");
        document.getElementById(`wiz-body-${n}`).hidden = true;
        btn.setAttribute("aria-expanded", "false");
        userPickedStep = true;
      } else {
        setExpandedStep(n, true);
      }
    });
  });

  document.getElementById("btn-go-setup")?.addEventListener("click", () => selectTab(document.getElementById("tab-setup")));
  document.getElementById("btn-complete-go-voice")?.addEventListener("click", () => selectTab(document.getElementById("tab-voice")));
  document.getElementById("btn-complete-test-mic")?.addEventListener("click", () => document.getElementById("btn-test-tone").click());

  function renderKbdGroup(container, keys) {
    container.replaceChildren();
    if (!keys || keys.length === 0) {
      const s = document.createElement("span");
      s.className = "muted-text";
      s.textContent = "未设置";
      container.appendChild(s);
      return;
    }
    keys.forEach((k, i) => {
      if (i > 0) {
        const plus = document.createElement("span");
        plus.className = "kbd-plus";
        plus.textContent = "+";
        container.appendChild(plus);
      }
      const kbd = document.createElement("kbd");
      kbd.textContent = displayKeyName(k);
      container.appendChild(kbd);
    });
  }

  function makeCheckBadge() {
    const el = document.createElement("span");
    el.className = "mode-check";
    el.setAttribute("aria-hidden", "true");
    el.innerHTML = '<svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 8.5 6.5 12 13 4.5"></polyline></svg>';
    return el;
  }

  function renderMicModes() {
    if (!appState || !appState.mic_modes) return;
    const grid = document.getElementById("mic-mode-grid");
    if (!grid) return;
    const { capabilities, protocolId } = remoteContext();
    const atvv = protocolId === "atvv";
    const restricted = {
      toggle: (capabilities.supports_toggle_mic ?? !atvv) === false,
      always_on: (capabilities.supports_always_on_mic ?? !atvv) === false,
    };
    const configured = appState.config.mic_mode || "hold";
    const cur = restricted[configured] ? "hold" : configured;
    const snapshot = JSON.stringify([cur, restricted, atvv, appState.mic_modes]);
    if (snapshot === lastMicModesSnapshot) return;
    lastMicModesSnapshot = snapshot;
    grid.replaceChildren();
    document.getElementById("mic-remote-cap-notice").hidden = !atvv;
    Object.entries(appState.mic_modes).forEach(([key, meta]) => {
      const copy = MIC_MODE_COPY[key] || { title: meta.short_label || meta.label || key, desc: meta.desc || "" };
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "mode-card";
      btn.setAttribute("aria-pressed", String(cur === key));

      const iconBox = document.createElement("span");
      iconBox.className = "mode-icon-box";
      iconBox.setAttribute("aria-hidden", "true");
      iconBox.innerHTML = MIC_MODE_ICONS[key] || MIC_MODE_ICONS.hold;

      const copyEl = document.createElement("span");
      copyEl.className = "mode-copy";
      const title = document.createElement("strong");
      title.textContent = copy.title;
      const desc = document.createElement("span");
      desc.textContent = copy.desc;
      copyEl.append(title, desc);

      btn.append(iconBox, copyEl, makeCheckBadge());
      if ((atvv && key === "hold") || restricted[key]) {
        const tag = document.createElement("span");
        tag.className = "mode-hardware-tag";
        tag.textContent = key === "hold" ? "硬件原生" : "仅 4S 支持";
        btn.classList.add("has-hardware-tag");
        btn.appendChild(tag);
        if (restricted[key]) {
          btn.setAttribute("aria-disabled", "true");
          if (atvv) btn.setAttribute("aria-describedby", "mic-remote-cap-notice");
        }
      }
      btn.addEventListener("click", async () => {
        if (restricted[key]) return;
        try {
          await api("/api/config", { method: "POST", body: JSON.stringify({ mic_mode: key }) });
          showToast(`已切换为「${copy.title}」`);
        } catch (err) {
          showToast(`切换失败：${err.message}`);
        }
      });
      grid.appendChild(btn);
    });
    const tip = document.getElementById("always-on-tip");
    if (tip) tip.hidden = cur !== "always_on";
  }

  // ── Acoustic Gestures ──
  function flashAcousticGesture(ev) {
    if (!ev || !ev.gesture) return;
    const g = ev.gesture;
    const pill = document.querySelector(`.ag-pill[data-gesture="${esc(g)}"]`);
    if (pill) {
      pill.classList.remove("is-triggered");
      void pill.offsetWidth;
      pill.classList.add("is-triggered");
      if (agFlashTimers[g]) clearTimeout(agFlashTimers[g]);
      agFlashTimers[g] = setTimeout(() => {
        pill.classList.remove("is-triggered");
        delete agFlashTimers[g];
      }, g === "blow" ? 960 : 880);
    }
    if (g === "double_tap" || g === "triple_tap" || g === "quad_tap") lastTapLevel = 0.96;
    if (g === "blow") lastBlowLevel = 0.92;

    const line = document.getElementById("ag-telemetry-line");
    if (line) {
      const label = AG_PLAIN_META[g]?.label || ev.label || g;
      const hasKeys = Array.isArray(ev.keys) && ev.keys.length > 0;
      const modeTag = ev.simulated
        ? "已模拟触发"
        : (ev.dry_run ? "已识别（未执行）" : (hasKeys ? "已识别并执行" : "已识别"));
      const suffix = !ev.simulated && !ev.dry_run && !hasKeys ? "（未绑定动作）" : "";
      line.textContent = `${modeTag}「${label}」${suffix}`;
    }
  }

  async function saveAcousticGestures(patch, toastMsg = "") {
    const cur = appState?.config?.acoustic_gestures || {};
    const next = {
      ...cur,
      ...patch,
      actions: {
        ...(cur.actions || {}),
        ...(patch.actions || {}),
      },
    };
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ acoustic_gestures: next }),
    });
    if (appState && res.state?.config?.acoustic_gestures) {
      appState.config.acoustic_gestures = res.state.config.acoustic_gestures;
    } else if (appState) {
      appState.config.acoustic_gestures = next;
    }
    if (appState && res.state?.acoustic_gesture_state) {
      appState.acoustic_gesture_state = res.state.acoustic_gesture_state;
    }
    renderAcousticGestures(true);
    if (toastMsg) showToast(toastMsg);
  }

  function renderAcousticGestures(force = false) {
    if (!appState) return;
    const card = document.getElementById("acoustic-gestures-card");
    if (!card) return;
    const cfg = appState.config.acoustic_gestures || {
      enabled: false,
      sensitivity: 1.0,
      cooldown_ms: 900,
      suppress_during_voice: true,
      actions: { double_tap: ["focus:toggle"], triple_tap: [], quad_tap: [], blow: ["vol_mute"] },
    };
    const st = appState.acoustic_gesture_state || {};
    const { capabilities, protocolId } = remoteContext();
    const limited = (capabilities.supports_acoustic_gestures ?? (protocolId !== "atvv")) === false;
    document.getElementById("ag-remote-cap-notice").hidden = !limited;
    const line = document.getElementById("ag-telemetry-line");
    if (line.dataset.hardwareLimited !== String(limited)) {
      line.dataset.hardwareLimited = String(limited);
      if (!st.local_mic_active) line.textContent = limited ? "可用电脑麦克风试感应" : "轻敲遥控器外壳 2～4 下，或对着顶部小孔吹气试试";
    }

    const chkEnabled = document.getElementById("chk-ag-enabled");
    if (chkEnabled) chkEnabled.checked = Boolean(cfg.enabled);

    const badge = document.getElementById("ag-status-badge");
    if (badge) {
      if (st.local_mic_active) {
        badge.className = "badge badge-accent";
        badge.textContent = st.local_mic_dry_run ? "电脑麦试玩中" : "电脑麦监听中";
      } else if (limited && cfg.enabled) {
        badge.className = "badge badge-neutral";
        badge.textContent = "遥控器待机不可用";
      } else if (st.voice_suppressed) {
        badge.className = "badge badge-warn";
        badge.textContent = "说话中暂停";
      } else if (cfg.enabled && st.remote_listening) {
        badge.className = "badge badge-ok";
        badge.textContent = "正在留意";
      } else if (cfg.enabled) {
        badge.className = "badge badge-warn";
        badge.textContent = "待连接遥控器";
      } else {
        badge.className = "badge badge-neutral";
        badge.textContent = "未开启";
      }
    }

    const listenTip = document.getElementById("ag-listen-tip");
    if (listenTip) listenTip.hidden = limited || !cfg.enabled;

    const sens = Number(cfg.sensitivity ?? 1.0);
    const sensEl = document.getElementById("slider-ag-sens");
    const sensVal = document.getElementById("ag-sens-val");
    if (sensEl) {
      sensEl.value = String(sens);
      syncSliderPct(sensEl);
    }
    if (sensVal) sensVal.textContent = `${sens.toFixed(1)}x`;

    const cd = Number(cfg.cooldown_ms ?? 900);
    const cdEl = document.getElementById("slider-ag-cooldown");
    const cdVal = document.getElementById("ag-cooldown-val");
    if (cdEl) {
      cdEl.value = String(cd);
      syncSliderPct(cdEl);
    }
    if (cdVal) cdVal.textContent = `${(cd / 1000).toFixed(1)} 秒`;

    const chkSup = document.getElementById("chk-ag-suppress");
    if (chkSup) chkSup.checked = cfg.suppress_during_voice !== false;

    const localBtn = document.getElementById("btn-ag-local-mic");
    if (localBtn) {
      const active = Boolean(st.local_mic_active);
      localBtn.textContent = active ? "停止试玩" : "用电脑麦克风试玩";
      localBtn.className = active ? "btn btn-danger-outline btn-sm" : "btn btn-secondary btn-sm";
    }

    const tbody = document.getElementById("ag-actions-tbody");
    if (!tbody) return;
    const snapJson = JSON.stringify({ actions: cfg.actions || {}, plat: appState.platform || "" });
    if (!force && snapJson === lastAcousticCfgJson) return;
    lastAcousticCfgJson = snapJson;

    tbody.replaceChildren();
    const options = getActionOptions();
    AG_GESTURE_ORDER.forEach((gid) => {
      const meta = AG_PLAIN_META[gid] || { label: gid, desc: "", glyph: "手" };
      const keys = (cfg.actions && Array.isArray(cfg.actions[gid])) ? cfg.actions[gid] : [];
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const titleWrap = document.createElement("div");
      titleWrap.className = "ag-row-title";
      const icon = document.createElement("span");
      icon.className = "ag-row-icon";
      icon.textContent = meta.glyph;
      const strong = document.createElement("strong");
      strong.textContent = meta.label;
      titleWrap.append(icon, strong);
      tdName.appendChild(titleWrap);

      const tdKeys = document.createElement("td");
      const kg = document.createElement("span");
      kg.className = "kbd-group";
      renderKbdGroup(kg, keys);
      tdKeys.appendChild(kg);

      const tdSel = document.createElement("td");
      const sel = document.createElement("select");
      sel.className = "select-input";
      sel.setAttribute("aria-label", `${meta.label} 执行动作`);
      populateGroupedSelect(sel, options, keys);
      sel.addEventListener("change", async () => {
        const opt = options[Number(sel.value)];
        if (!opt || opt.keys === null) return;
        try {
          await saveAcousticGestures(
            { actions: { [gid]: opt.keys } },
            `已更新「${meta.label}」动作`
          );
        } catch (err) {
          showToast(`保存失败：${err.message}`);
          renderAcousticGestures(true);
        }
      });
      tdSel.appendChild(sel);

      const tdTest = document.createElement("td");
      const testBtn = document.createElement("button");
      testBtn.type = "button";
      testBtn.className = "btn btn-secondary btn-sm";
      testBtn.textContent = "演练";
      testBtn.addEventListener("click", async () => {
        try {
          const dryRun = Boolean(document.getElementById("chk-ag-dry-run")?.checked && st.local_mic_active);
          const r = await api("/api/acoustic-gestures/simulate", {
            method: "POST",
            body: JSON.stringify({ gesture: gid, dry_run: dryRun }),
          });
          if (r.event) flashAcousticGesture(r.event);
          showToast(dryRun ? `已演练「${meta.label}」` : `已触发「${meta.label}」`);
        } catch (err) {
          showToast(`演练失败：${err.message}`);
        }
      });
      tdTest.appendChild(testBtn);

      tr.append(tdName, tdKeys, tdSel, tdTest);
      tbody.appendChild(tr);
    });
  }

  // ── Dual-Frequency Ultrasonic Doppler Radar ──
  function flashDopplerGesture(ev) {
    if (!ev || !ev.gesture) return;
    const g = ev.gesture;
    const pill = document.querySelector(`.dp-pill[data-doppler-gesture="${esc(g)}"]`);
    if (pill) {
      pill.classList.remove("is-triggered");
      void pill.offsetWidth;
      pill.classList.add("is-triggered");
      if (dpFlashTimers[g]) clearTimeout(dpFlashTimers[g]);
      dpFlashTimers[g] = setTimeout(() => {
        pill.classList.remove("is-triggered");
        delete dpFlashTimers[g];
      }, 920);
    }
    if (ev.left_up) lastDpLeftUp = Math.max(lastDpLeftUp, Number(ev.left_up));
    if (ev.left_down) lastDpLeftDn = Math.max(lastDpLeftDn, Number(ev.left_down));
    if (ev.right_up) lastDpRightUp = Math.max(lastDpRightUp, Number(ev.right_up));
    if (ev.right_down) lastDpRightDn = Math.max(lastDpRightDn, Number(ev.right_down));

    const line = document.getElementById("dp-telemetry-line");
    if (line) {
      const label = DP_PLAIN_META[g]?.label || ev.label || g;
      const lag = ev.lag_ms != null ? `（时差 ${Math.round(Number(ev.lag_ms))} ms）` : "";
      const modeTag = ev.simulated ? "已演练" : (ev.dry_run ? "已识别（仅提示）" : "已识别并执行");
      line.textContent = `${modeTag}「${label}」${lag}`;
    }
  }

  async function saveDopplerRadar(patch, toastMsg = "") {
    const cur = appState?.config?.doppler_radar || {};
    const next = {
      ...cur,
      ...patch,
      actions: {
        ...(cur.actions || {}),
        ...(patch.actions || {}),
      },
    };
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ doppler_radar: next }),
    });
    if (appState && res.state?.config?.doppler_radar) {
      appState.config.doppler_radar = res.state.config.doppler_radar;
    } else if (appState) {
      appState.config.doppler_radar = next;
    }
    if (appState && res.state?.doppler_radar_state) {
      appState.doppler_radar_state = res.state.doppler_radar_state;
    }
    renderDopplerRadar(true);
    if (toastMsg) showToast(toastMsg);
  }

  function renderDopplerRadar(force = false) {
    if (!appState) return;
    const card = document.getElementById("doppler-radar-card");
    if (!card) return;
    const cfg = appState.config.doppler_radar || {
      freq_left: 18200,
      freq_right: 19200,
      amplitude: 0.18,
      sensitivity: 1.0,
      cooldown_ms: 900,
      actions: {
        doppler_swipe_left: ["prev_track"],
        doppler_swipe_right: ["next_track"],
        doppler_push: ["play_pause"],
        doppler_pull: ["vol_mute"],
      },
    };
    const st = appState.doppler_radar_state || {};
    const active = Boolean(st.active);
    const metrics = st.metrics || {};

    const badge = document.getElementById("dp-status-badge");
    if (badge) {
      if (dopplerSweeping) {
        badge.className = "badge badge-warn";
        badge.textContent = "高频自检中";
      } else if (active && metrics.calibrating) {
        badge.className = "badge badge-warn";
        badge.textContent = "基线校准中";
      } else if (active) {
        badge.className = "badge badge-accent";
        badge.textContent = st.dry_run ? "雷达试玩中" : "雷达联动中";
      } else {
        badge.className = "badge badge-neutral";
        badge.textContent = "未开启";
      }
    }

    const flKhz = (Number(cfg.freq_left || 18200) / 1000).toFixed(1);
    const frKhz = (Number(cfg.freq_right || 19200) / 1000).toFixed(1);
    const flEl = document.getElementById("dp-freq-left-label");
    const frEl = document.getElementById("dp-freq-right-label");
    if (flEl) flEl.textContent = `左声道 · ${flKhz} kHz`;
    if (frEl) frEl.textContent = `右声道 · ${frKhz} kHz`;

    const sens = Number(cfg.sensitivity ?? 1.0);
    const sensEl = document.getElementById("slider-dp-sens");
    const sensVal = document.getElementById("dp-sens-val");
    if (sensEl) { sensEl.value = String(sens); syncSliderPct(sensEl); }
    if (sensVal) sensVal.textContent = `${sens.toFixed(1)}x`;

    const cd = Number(cfg.cooldown_ms ?? 900);
    const cdEl = document.getElementById("slider-dp-cooldown");
    const cdVal = document.getElementById("dp-cooldown-val");
    if (cdEl) { cdEl.value = String(cd); syncSliderPct(cdEl); }
    if (cdVal) cdVal.textContent = `${(cd / 1000).toFixed(1)} 秒`;

    const amp = Number(cfg.amplitude ?? 0.26);
    const ampEl = document.getElementById("slider-dp-amp");
    const ampVal = document.getElementById("dp-amp-val");
    if (ampEl) { ampEl.value = String(amp); syncSliderPct(ampEl); }
    if (ampVal) ampVal.textContent = `${Math.round(amp * 100)}%`;

    const toggleBtn = document.getElementById("btn-dp-toggle");
    if (toggleBtn) {
      toggleBtn.textContent = active ? "停止雷达" : "启动双频雷达";
      toggleBtn.className = active ? "btn btn-danger-outline btn-sm" : "btn btn-primary btn-sm";
      toggleBtn.disabled = dopplerSweeping;
    }
    const sweepBtn = document.getElementById("btn-dp-sweep");
    if (sweepBtn) {
      sweepBtn.disabled = dopplerSweeping;
      sweepBtn.textContent = dopplerSweeping ? "正在扫频…" : "声卡高频自检";
    }

    const sweepSum = document.getElementById("dp-sweep-summary");
    if (sweepSum && st.last_sweep) {
      const sw = st.last_sweep;
      const rl = Number(sw.recommended_freq_left || 18200);
      const rr = Number(sw.recommended_freq_right || 19200);
      const lDb = sw.left_snr_db?.[String(Math.round(rl))] ?? "--";
      const rDb = sw.right_snr_db?.[String(Math.round(rr))] ?? "--";
      sweepSum.textContent = sw.stereo_ready
        ? `自检通过：推荐左 ${(rl / 1000).toFixed(1)} kHz (${lDb} dB) / 右 ${(rr / 1000).toFixed(1)} kHz (${rDb} dB)`
        : `自检完成：左 ${(rl / 1000).toFixed(1)} kHz (${lDb} dB) / 右 ${(rr / 1000).toFixed(1)} kHz (${rDb} dB)，建议提高音量或检查系统降噪`;
    }

    renderDopplerDeviceSelects(cfg, force);

    const tbody = document.getElementById("dp-actions-tbody");
    if (!tbody) return;
    const snapJson = JSON.stringify({ actions: cfg.actions || {}, plat: appState.platform || "" });
    if (!force && snapJson === lastDopplerCfgJson) return;
    lastDopplerCfgJson = snapJson;

    tbody.replaceChildren();
    const options = getActionOptions();
    DP_GESTURE_ORDER.forEach((gid) => {
      const meta = DP_PLAIN_META[gid] || { label: gid, glyph: "波" };
      const keys = (cfg.actions && Array.isArray(cfg.actions[gid])) ? cfg.actions[gid] : [];
      const tr = document.createElement("tr");

      const tdName = document.createElement("td");
      const titleWrap = document.createElement("div");
      titleWrap.className = "ag-row-title";
      const icon = document.createElement("span");
      icon.className = "ag-row-icon";
      icon.textContent = meta.glyph;
      const strong = document.createElement("strong");
      strong.textContent = meta.label;
      titleWrap.append(icon, strong);
      tdName.appendChild(titleWrap);

      const tdKeys = document.createElement("td");
      const kg = document.createElement("span");
      kg.className = "kbd-group";
      renderKbdGroup(kg, keys);
      tdKeys.appendChild(kg);

      const tdSel = document.createElement("td");
      const sel = document.createElement("select");
      sel.className = "select-input";
      sel.setAttribute("aria-label", `${meta.label} 执行动作`);
      populateGroupedSelect(sel, options, keys);
      sel.addEventListener("change", async () => {
        const opt = options[Number(sel.value)];
        if (!opt || opt.keys === null) return;
        try {
          await saveDopplerRadar({ actions: { [gid]: opt.keys } }, `已更新「${meta.label}」动作`);
        } catch (err) {
          showToast(`保存失败：${err.message}`);
          renderDopplerRadar(true);
        }
      });
      tdSel.appendChild(sel);

      const tdTest = document.createElement("td");
      const testBtn = document.createElement("button");
      testBtn.type = "button";
      testBtn.className = "btn btn-secondary btn-sm";
      testBtn.textContent = "演练";
      testBtn.addEventListener("click", async () => {
        try {
          const dryRun = Boolean(document.getElementById("chk-dp-dry-run")?.checked);
          const r = await api("/api/doppler-radar/simulate", {
            method: "POST",
            body: JSON.stringify({ gesture: gid, dry_run: dryRun }),
          });
          if (r.event) flashDopplerGesture(r.event);
          showToast(dryRun ? `已演练「${meta.label}」` : `已触发「${meta.label}」`);
        } catch (err) {
          showToast(`演练失败：${err.message}`);
        }
      });
      tdTest.appendChild(testBtn);

      tr.append(tdName, tdKeys, tdSel, tdTest);
      tbody.appendChild(tr);
    });
  }

  function renderDopplerDeviceSelects(cfg, force = false) {
    const outSel = document.getElementById("sel-dp-output");
    const inSel = document.getElementById("sel-dp-input");
    const hint = document.getElementById("dp-device-hint");
    if (!outSel || !inSel) return;

    const inv = appState?.doppler_audio_devices || null;
    const curOut = String(cfg.output_device || "auto");
    const curIn = String(cfg.input_device || "auto");
    const snap = JSON.stringify({ inv, curOut, curIn });
    if (!force && snap === lastDopplerDevicesJson) return;
    lastDopplerDevicesJson = snap;

    const fillSelect = (sel, list, curVal, autoObj, emptyAutoText) => {
      sel.replaceChildren();
      const optAuto = document.createElement("option");
      optAuto.value = "auto";
      optAuto.textContent = autoObj?.name
        ? `自动推荐 · ${autoObj.name}`
        : emptyAutoText;
      sel.appendChild(optAuto);

      let matched = curVal === "auto";
      (Array.isArray(list) ? list : []).forEach((d) => {
        const opt = document.createElement("option");
        opt.value = d.name;
        const tags = [];
        if (d.is_virtual) tags.push("虚拟");
        if (d.is_loopback) tags.push("回环");
        if (d.is_default) tags.push("默认");
        const suffix = tags.length ? ` [${tags.join("/")}]` : "";
        opt.textContent = `${d.name} (${d.channels}ch)${suffix}`;
        if (d.name === curVal) matched = true;
        sel.appendChild(opt);
      });
      if (!matched && curVal) {
        const optCustom = document.createElement("option");
        optCustom.value = curVal;
        optCustom.textContent = `${curVal} [离线]`;
        sel.appendChild(optCustom);
      }
      sel.value = curVal || "auto";
    };

    fillSelect(
      outSel,
      inv?.outputs,
      curOut,
      inv?.auto_output,
      "自动选择（避开虚拟扬声器）"
    );
    fillSelect(
      inSel,
      inv?.inputs,
      curIn,
      inv?.auto_input,
      "自动选择（未检测到物理麦）"
    );

    if (hint) {
      if (inv && inv.ok !== false && !inv.has_physical_input) {
        const virtNames = (inv.virtual_only_inputs || []).slice(0, 3).join("、");
        hint.textContent = virtNames
          ? `未检测到物理麦克风（仅发现虚拟设备：${virtNames}）。请插入 USB/3.5mm 物理麦克风后点「刷新设备」。`
          : "未检测到物理麦克风，请插入物理麦克风后点「刷新设备」。";
        hint.hidden = false;
      } else {
        hint.textContent = "";
        hint.hidden = true;
      }
    }
  }

  // ── Voice Presets ──
  function renderPresets() {
    if (!appState || !appState.presets) return;
    const grid = document.getElementById("preset-grid");
    grid.replaceChildren();
    const cur = appState.config.voice_preset;
    const presetEntries = Object.entries(appState.presets);
    presetEntries.forEach(([key, meta]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.setAttribute("aria-pressed", String(cur === key));

      const name = document.createElement("span");
      name.className = "preset-name";
      if (key === "wetype_mac_toggle") {
        name.textContent = "微信输入法（开关）";
      } else {
        name.textContent = (meta.short_label || meta.label || key).replace(/\s*\(.*?\)\s*$/, "");
      }

      const desc = document.createElement("span");
      desc.className = "preset-desc";
      desc.textContent = meta.mode === "audio_only"
        ? "只输出声音，不自动按快捷键"
        : (meta.mode === "tap" ? "按一下开始，再按一下结束" : (meta.mode === "double_tap" ? "双击触发语音输入" : "按住语音键持续说话"));

      btn.append(name, desc);
      if (meta.keys?.length) {
        const kg = document.createElement("span");
        kg.className = "kbd-group";
        renderKbdGroup(kg, meta.keys);
        btn.appendChild(kg);
      }
      btn.appendChild(makeCheckBadge());
      btn.addEventListener("click", async () => {
        try {
          await api("/api/preset", { method: "POST", body: JSON.stringify({ preset: key }) });
          showToast(`已切换为「${name.textContent}」`);
        } catch (err) {
          showToast(`切换失败：${err.message}`);
        }
      });
      grid.appendChild(btn);
    });

    const cBtn = document.createElement("button");
    cBtn.type = "button";
    const isOrphanRow = presetEntries.length % 3 === 0;
    cBtn.className = isOrphanRow ? "preset-card preset-card-wide" : "preset-card";
    cBtn.setAttribute("aria-pressed", String(cur === "custom"));
    const cv = appState.config.custom_voice || { mode: "hold", keys: [] };
    const copyWrap = document.createElement("span");
    copyWrap.className = "preset-wide-copy";
    const cname = document.createElement("span");
    cname.className = "preset-name";
    cname.textContent = "自定义快捷键";
    const cdesc = document.createElement("span");
    cdesc.className = "preset-desc";
    cdesc.textContent = cv.keys?.length
      ? (cv.mode === "tap" ? "按一下开关" : "按住说话")
      : "点此录制你常用输入法的快捷键";
    copyWrap.append(cname, cdesc);
    cBtn.appendChild(copyWrap);
    if (cv.keys?.length) {
      const ckg = document.createElement("span");
      ckg.className = "kbd-group";
      renderKbdGroup(ckg, cv.keys);
      cBtn.appendChild(ckg);
    }
    cBtn.appendChild(makeCheckBadge());
    cBtn.addEventListener("click", () => {
      appState.config.voice_preset = "custom";
      document.getElementById("custom-voice-box").hidden = false;
      customDraftKeys = [...(cv.keys || [])];
      document.getElementById("cv-mode").value = cv.mode || "hold";
      renderKbdGroup(document.getElementById("cv-keys-preview"), customDraftKeys);
      renderPresets();
    });
    grid.appendChild(cBtn);
    document.getElementById("custom-voice-box").hidden = cur !== "custom";
  }

  // ── Remote hardware: detected device, persistent preference, and local previews ──
  const TV_TOKEN = "kbd:0x35";
  const VOICE_TOKEN = "kbd:0x3E";
  const AUTO_REMOTE_LABEL = "自动识别 4S / 2 / 2 Pro";
  const MAC_BLUETOOTH_HINT = "小米遥控器 2 / 2 Pro 可用 Mac 内置蓝牙直连语音；小米电视 4S 或需要 2 / 2 Pro 全部 13 键时，请使用独立 USB 蓝牙棒。";
  const CONNECTED_STATUSES = new Set(["connected", "recording", "always_on"]);
  const REMOTE_DESIGN = {
    xiaomi_4s: { short: "4S", label: "小米电视 4S", hardware_code: "2717:32B8", voice_protocol: "hid_msbc", button_count: 12, power_source: "7 号电池 × 2", pairing_hint: "同时按住横排「主页键 + 菜单键」约 2 秒进入配对。" },
    xiaomi_2: { short: "2 代", label: "小米遥控器 2", hardware_code: "RC001", voice_protocol: "atvv", button_count: 13, power_source: "7 号电池 × 2", pairing_hint: "同时按住左列「主页键 + 菜单键」3–5 秒，直到顶部指示灯闪烁。" },
    xiaomi_2_pro: { short: "2 Pro", label: "小米遥控器 2 Pro", hardware_code: "RC003", voice_protocol: "atvv", button_count: 13, power_source: "Type-C 充电", pairing_hint: "同时按住左列「主页键 + 菜单键」3–5 秒，直到顶部指示灯闪烁。" },
  };
  const REMOTE_PROTOCOL = {
    hid_msbc: { badge: "mSBC", name: "HID-mSBC", spec: "HID · 16 kHz mSBC" },
    atvv: { badge: "ATVV", name: "ATVV", spec: "ATVV · 16 kHz IMA-ADPCM" },
  };
  let previewForConnection = null;
  let pairPreview = "";
  let pendingPreference = null;
  let preferenceQueue = Promise.resolve();
  let lastMicModesSnapshot = "";
  let lastMappingSnapshot = "";
  let lastRemoteIdentity = "";
  const heldRemoteKeys = new Set();

  function remoteModel(id) {
    if (!Object.prototype.hasOwnProperty.call(REMOTE_DESIGN, id)) return null;
    const entry = appState?.remote_models?.find((model) => model.model_id === id);
    return { ...REMOTE_DESIGN[id], ...entry, id, label: shortRemoteLabel(entry?.label || REMOTE_DESIGN[id].label) };
  }

  function shortRemoteLabel(label) {
    return label.replace("小米蓝牙遥控器", "小米遥控器").replace("小米电视 4S 遥控器", "小米电视 4S");
  }

  function remoteContext() {
    const ble = appState?.ble || {};
    const connected = CONNECTED_STATUSES.has(ble.status);
    const actual = connected ? remoteModel(ble.remote_model) : null;
    const preference = pendingPreference ?? appState?.config?.preferred_remote_model ?? "auto";
    const preferred = remoteModel(preference);
    const effective = actual || preferred || remoteModel("xiaomi_4s");
    const stage = (connected && previewForConnection?.device === ble.remote_model && remoteModel(previewForConnection.model)) || effective;
    // A preview never changes the active capabilities of a connected device.
    const capabilities = {
      ...effective.capabilities,
      ...(connected ? ble.capabilities : null),
    };
    const protocolId = (connected && ble.voice_protocol) || effective.voice_protocol;
    const protocol = REMOTE_PROTOCOL[protocolId];
    return { ble, connected, actual, preferred, preference, effective, stage, capabilities, protocolId, protocol };
  }

  function setText(id, text) {
    const el = document.getElementById(id);
    if (el.textContent !== text) el.textContent = text;
  }

  function setModelButtons(group, modelId) {
    group.querySelectorAll("[data-model]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.model === modelId));
    });
  }

  function renderRemoteViews() {
    const { ble, connected, actual, preferred, preference, effective, stage, protocol } = remoteContext();
    const identity = connected ? (ble.remote_model || "connected") : "";
    if (identity !== lastRemoteIdentity) {
      heldRemoteKeys.clear();
      if (previewForConnection?.device !== identity) previewForConnection = null;
      pairPreview = "";
      lastRemoteIdentity = identity;
    }
    const stageIsLive = connected && (!actual || stage.id === actual.id);
    const actualLabel = connected && (ble.remote_model_label ? shortRemoteLabel(ble.remote_model_label) : actual?.label || ble.device_name);
    const displayLabel = actualLabel || preferred?.label || AUTO_REMOTE_LABEL;
    setText("dock-model-name", displayLabel);
    document.getElementById("dock-model-name").title = displayLabel;
    setText("dock-model-protocol", protocol?.badge || "");
    document.getElementById("dock-model-protocol").hidden = !(connected || preferred) || !protocol;
    setText("stat-link-spec", protocol?.spec || "");
    document.getElementById("stat-link-spec").hidden = !(connected || preferred) || !protocol;
    setText("chain-remote-label", actualLabel || preferred?.label ? `${displayLabel}${protocol ? ` · ${protocol.badge}` : ""}` : "小米遥控器 4S / 2 / 2 Pro");

    const shell = document.getElementById("remote-shell");
    const layout = stage.layout_id || stage.id;
    if (shell.dataset.layout !== layout) {
      document.getElementById("rc-tooltip").hidden = true;
      // Keep keyboard focus order aligned with the physical layout.
      const voice = shell.querySelector(".rc-voice");
      if (layout === "xiaomi_4s") shell.querySelector(".rc-nav-row").after(voice);
      else shell.querySelector(".rc-top-row").append(voice);
      shell.dataset.layout = layout;
    }
    shell.querySelector(".rc-tv").hidden = stage.id === "xiaomi_4s";
    shell.classList.toggle("is-recording", stageIsLive && ["recording", "always_on"].includes(ble.status));
    shell.classList.toggle("is-charging", stageIsLive && ble.power_state === "charging");
    shell.querySelectorAll("[data-token]").forEach((button) => {
      button.classList.toggle("is-active", stageIsLive && heldRemoteKeys.has(button.dataset.token));
    });
    setText("rc-brand", stage.id === "xiaomi_4s" ? "MI" : "xiaomi");
    setText("rc-spec-code", (stageIsLive && ble.hardware_code) || stage.hardware_code);
    setText("rc-spec-keys", `${stage.button_count} 键`);
    setText("rc-spec-power", stage.id === "xiaomi_2_pro" ? "Type-C 充电" : stage.power_source);
    setText("rc-spec-protocol", REMOTE_PROTOCOL[stage.voice_protocol]?.name || "—");
    setModelButtons(document.querySelector(".stage-controls"), stage.id);
    const auto = document.getElementById("btn-remote-auto");
    auto.hidden = connected;
    auto.setAttribute("aria-pressed", String(preference === "auto"));
    const identified = document.getElementById("remote-identified");
    identified.hidden = !actual;
    setText("remote-identified", actual ? `已识别 · ${actual.short}` : "");

    const notice = document.getElementById("mapping-transport-notice");
    const voiceOnly = connected && ble.transport_mode === "corebluetooth_atvv" && ble.hid_keys_available === false;
    const fullKeys = connected && stageIsLive && ble.transport_mode === "usb_hci" && ble.hid_keys_available !== false;
    notice.hidden = !voiceOnly && stage.voice_protocol !== "atvv";
    notice.classList.toggle("is-limited", voiceOnly);
    setText("mapping-transport-notice", voiceOnly
      ? "当前已通过 Mac 内置蓝牙直连 ATVV 语音；如需自定义全部 13 键，请使用独立 USB 蓝牙棒。"
      : fullKeys
        ? "USB 直通已启用全部 13 键，无需额外内核驱动或关闭 Secure Boot。"
        : "使用独立 USB 蓝牙棒直通可用全部 13 键，无需额外内核驱动或关闭 Secure Boot。");

    const pairing = remoteModel(pairPreview) || effective;
    document.getElementById("pair-layout").dataset.layout = pairing.layout_id || pairing.id;
    setModelButtons(document.querySelector(".pair-models"), pairing.id);
    setText("pair-model-instruction", pairing.pairing_hint.replace(/[。.]?$/, "。"));
    document.getElementById("pair-pro-wake").hidden = pairing.id !== "xiaomi_2_pro";
  }

  function selectRemoteLayout(model) {
    if (!appState || recordingTarget) {
      if (recordingTarget) showToast("请先完成或取消快捷键录制");
      return;
    }
    const { ble, connected, preference } = remoteContext();
    pairPreview = "";
    if (connected) {
      previewForConnection = { device: ble.remote_model, model };
    } else if (model !== preference) {
      pendingPreference = model;
      preferenceQueue = preferenceQueue.then(async () => {
        // Skip a queued selection already superseded by a more recent click.
        if (pendingPreference !== model) return;
        try {
          await api("/api/config", { method: "POST", body: JSON.stringify({ preferred_remote_model: model }) });
          appState.config.preferred_remote_model = model;
        } catch (err) {
          if (pendingPreference === model) showToast(`型号偏好保存失败：${err.message}`);
        } finally {
          if (pendingPreference === model) {
            pendingPreference = null;
            renderRemoteSelection();
          }
        }
      });
    }
    renderRemoteSelection();
  }

  function renderRemoteSelection() {
    renderRemoteViews();
    renderMicModes();
    renderAcousticGestures();
    if (!recordingTarget) renderMappings();
    renderSetup();
  }

  document.querySelectorAll(".stage-controls [data-model]").forEach((btn) => {
    btn.addEventListener("click", () => selectRemoteLayout(btn.dataset.model));
  });
  document.getElementById("btn-remote-auto").addEventListener("click", () => selectRemoteLayout("auto"));
  document.querySelectorAll(".pair-models [data-model]").forEach((btn) => {
    btn.addEventListener("click", () => {
      pairPreview = btn.dataset.model;
      renderRemoteViews();
    });
  });

  // ── Key Mappings & Remote Model Tooltips ──
  const REPEAT_BEHAVIOR_KINDS = new Set([
    "hold_repeat",
    "tap_repeat",
    "mod_hold_repeat",
    "sticky",
  ]);

  function updateRemoteAriaLabels() {
    const map = appState?.config?.button_mappings || {};
    document.querySelectorAll(".remote-shell [data-token]").forEach((btn) => {
      const tok = btn.dataset.token;
      if (tok === "kbd:0x3E") {
        btn.setAttribute("aria-label", "语音键（固定用于说话），前往语音控制");
        return;
      }
      const label = BUTTON_LABELS[tok] || tok;
      const shortcut = formatKeysPlain(map[tok] || []);
      btn.setAttribute("aria-label", `${label}，当前：${shortcut}`);
    });
  }

  function renderMappings() {
    if (!appState) return;
    const tbody = document.getElementById("mapping-tbody");
    const table = document.getElementById("mapping-table");
    if (!tbody) return;
    const { stage, actual, connected } = remoteContext();
    const map = appState.config.button_mappings || {};
    const behaviors = appState.button_hold_behaviors || {};
    const fallbackKeys = Object.keys(BUTTON_LABELS).filter((token) => token.startsWith("kbd:") && (token !== TV_TOKEN || stage.id !== "xiaomi_4s"));
    const primary = new Set((stage.capabilities?.primary_button_tokens || fallbackKeys).filter((token) => token !== VOICE_TOKEN));
    const orderedKeys = new Set([...primary, ...Object.keys(map), ...Object.keys(BUTTON_LABELS).filter((token) => token.startsWith("cc:"))]);
    const snapshot = JSON.stringify([Array.from(orderedKeys), stage.id, map, behaviors, appState.platform, recordingTarget, recordedCombo, extendedKeysOpen]);
    if (snapshot === lastMappingSnapshot) return;
    lastMappingSnapshot = snapshot;
    tbody.replaceChildren();

    let extendedCount = 0;
    orderedKeys.forEach((token) => {
      const keys = map[token] || [];
      const beh = behaviors[token];
      const isExtended = !primary.has(token) && (token.startsWith("cc:") || token === TV_TOKEN);
      if (isExtended) extendedCount += 1;
      const isRec = recordingTarget && recordingTarget.type === "mapping" && recordingTarget.token === token;

      const tr = document.createElement("tr");
      tr.dataset.token = token;
      if (isExtended) tr.classList.add("is-extended");
      if (isRec) tr.classList.add("is-recording");
      if (token === TV_TOKEN && !isExtended) tr.classList.add("is-tv");
      if (connected && (!actual || actual.id === stage.id) && heldRemoteKeys.has(token)) tr.classList.add("is-active", "is-highlighted");

      const tdName = document.createElement("td");
      const wrap = document.createElement("div");
      wrap.className = "key-name-cell";
      const glyph = document.createElement("span");
      glyph.className = "key-glyph";
      glyph.setAttribute("aria-hidden", "true");
      if (BUTTON_GLYPHS[token] === "PWR") glyph.innerHTML = POWER_ICON_SVG;
      else glyph.textContent = BUTTON_GLYPHS[token] || "•";
      const meta = document.createElement("div");
      meta.className = "key-meta";
      const strong = document.createElement("strong");
      strong.textContent = BUTTON_LABELS[token] || "其他按键";
      meta.appendChild(strong);
      if (token === TV_TOKEN && !isExtended) {
        const code = document.createElement("span");
        code.className = "mapping-token mono";
        code.textContent = TV_TOKEN;
        meta.appendChild(code);
      }
      if (beh && beh.kind && beh.kind !== "none" && beh.badge) {
        const badge = document.createElement("span");
        const isRepeat = REPEAT_BEHAVIOR_KINDS.has(beh.kind);
        badge.className = `hold-badge ${isRepeat ? "hold-badge-repeat" : "hold-badge-once"}`;
        badge.textContent = isRepeat ? "长按连发" : (beh.kind === "hold_once" ? "长按保持" : "单次触发");
        if (beh.detail) badge.title = beh.detail;
        meta.appendChild(badge);
      }
      wrap.append(glyph, meta);
      tdName.appendChild(wrap);

      const tdKeys = document.createElement("td");
      if (isRec) {
        const pill = document.createElement("span");
        pill.className = "recording-live-pill";
        pill.id = "recording-live-preview";
        pill.textContent = recordedCombo.length ? formatKeysPlain(recordedCombo) : "请按下组合键… (Esc 取消)";
        tdKeys.appendChild(pill);
      } else {
        const kgrp = document.createElement("span");
        kgrp.className = "kbd-group";
        renderKbdGroup(kgrp, keys);
        tdKeys.appendChild(kgrp);
      }

      const tdSel = document.createElement("td");
      const sel = document.createElement("select");
      sel.className = "select-input";
      sel.setAttribute("aria-label", `${BUTTON_LABELS[token] || token} 常用动作`);
      const options = getActionOptions();
      populateGroupedSelect(sel, options, keys);
      sel.addEventListener("change", async () => {
        const opt = options[Number(sel.value)];
        if (!opt || opt.keys === null) return;
        try {
          const r = await api("/api/mappings", {
            method: "POST",
            body: JSON.stringify({ token, keys: opt.keys }),
          });
          appState.config.button_mappings = r.button_mappings;
          if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
          renderMappings();
          showToast(`已设置：${BUTTON_LABELS[token] || token}`);
        } catch (err) {
          showToast(`保存失败：${err.message}`);
        }
      });
      tdSel.appendChild(sel);

      const tdRec = document.createElement("td");
      const recBtn = document.createElement("button");
      recBtn.type = "button";
      recBtn.className = isRec ? "btn btn-recording btn-sm" : "btn btn-secondary btn-sm";
      recBtn.textContent = isRec ? "完成" : "录制";
      recBtn.addEventListener("click", () => {
        if (isRec) stopRecording(true);
        else startRecording({ type: "mapping", token });
      });
      tdRec.appendChild(recBtn);

      tr.append(tdName, tdKeys, tdSel, tdRec);
      tbody.appendChild(tr);
    });

    const toggleExtBtn = document.getElementById("btn-toggle-extended-keys");
    if (toggleExtBtn) {
      toggleExtBtn.hidden = extendedCount === 0;
      toggleExtBtn.setAttribute("aria-expanded", String(extendedKeysOpen));
      const span = toggleExtBtn.querySelector("span");
      if (span) {
        span.textContent = extendedKeysOpen
          ? "收起兼容按键"
          : `展开更多兼容按键（${extendedCount} 个，通常无需修改）`;
      }
    }
    if (table) table.classList.toggle("show-extended", extendedKeysOpen);
    updateRemoteAriaLabels();
  }

  document.getElementById("btn-toggle-extended-keys")?.addEventListener("click", () => {
    extendedKeysOpen = !extendedKeysOpen;
    renderMappings();
  });

  // Remote hover tooltip
  const rcTooltip = document.getElementById("rc-tooltip");
  document.querySelectorAll(".remote-shell [data-token]").forEach((btn) => {
    const showKeyTooltip = () => {
      if (!rcTooltip || !appState) return;
      const tok = btn.dataset.token;
      const shortcut = formatKeysPlain(appState.config.button_mappings?.[tok] || []);
      rcTooltip.textContent = tok === VOICE_TOKEN ? "语音键 · 固定用于说话输入" : `${BUTTON_LABELS[tok] || tok} → ${shortcut}`;
      rcTooltip.hidden = false;
    };
    const hideKeyTooltip = () => { if (rcTooltip) rcTooltip.hidden = true; };
    btn.addEventListener("pointerenter", showKeyTooltip);
    btn.addEventListener("pointerleave", hideKeyTooltip);
    btn.addEventListener("focus", showKeyTooltip);
    btn.addEventListener("blur", hideKeyTooltip);
    btn.addEventListener("click", () => {
      const tok = btn.dataset.token;
      if (tok === VOICE_TOKEN) {
        document.getElementById("tab-voice").click();
        document.getElementById("tab-voice").focus();
        return;
      }
      if (tok && tok.startsWith("cc:") && !extendedKeysOpen) {
        extendedKeysOpen = true;
        renderMappings();
      }
      const row = document.querySelector(`#mapping-tbody tr[data-token="${esc(tok)}"]`);
      if (row) {
        row.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth", block: "nearest" });
        row.querySelector("select")?.focus({ preventScroll: true });
        row.classList.add("is-located");
        setTimeout(() => row.classList.remove("is-located"), 1200);
      }
    });
  });

  // ── Platform Copy & Environment ──
  function makeChip(text, cls = "") {
    const s = document.createElement("span");
    s.className = `env-chip ${cls}`.trim();
    s.textContent = text;
    return s;
  }

  function applyPlatformCopy() {
    const isMac = isMacPlatform();
    const s1Title = document.getElementById("wiz-step1-title");
    const s1Sub = document.getElementById("wiz-vb-subtitle");
    const flowOut = document.getElementById("wiz-flow-out-name");
    const trustRow = document.getElementById("wiz-trust-row");
    const impSum = document.getElementById("wiz-import-summary");
    const impDesc = document.getElementById("wiz-import-desc");
    const impBtn = document.getElementById("btn-import-vbcable");
    const impInput = document.getElementById("input-vbcable-file");
    const s2Title = document.getElementById("wiz-step2-title");
    const s2Sub = document.getElementById("wiz-step2-subtitle");
    const restoreBtn = document.getElementById("btn-restore-bt");
    const pluginsDesc = document.getElementById("plugins-desc-text");
    if (isMac) {
      if (s1Title) s1Title.textContent = "安装虚拟麦克风（BlackHole 2ch）";
      if (s1Sub) s1Sub.textContent = "让电脑把遥控器识别为通用麦克风，自动保护 Mac 扬声器";
      if (flowOut) flowOut.textContent = "BlackHole 2ch";
      if (trustRow) {
        trustRow.replaceChildren(
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "自动保护原有扬声器" }),
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "官方签名与安全校验" }),
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "安装时需输入一次开机密码" })
        );
      }
      if (impSum) impSum.textContent = "下载较慢或离线？手动导入 BlackHole 安装包";
      if (impDesc) impDesc.textContent = "点击一键安装会自动下载并校验 BlackHole 2ch 官方安装包（需一次管理员密码完成安装）。也可手动导入本地 .pkg 或包含 .pkg 的 .zip（上限 18 MB）。";
      if (impBtn) impBtn.textContent = "导入本地 PKG / ZIP";
      if (impInput) impInput.accept = ".pkg,.zip";
      if (s2Title) s2Title.textContent = "选择蓝牙适配器";
      if (s2Sub) s2Sub.textContent = "2 / 2 Pro 可用内置蓝牙收音；4S 或完整 13 键映射需独立 USB 蓝牙棒";
      if (restoreBtn) restoreBtn.textContent = "取消选择适配器";
      if (pluginsDesc) {
        pluginsDesc.textContent = "如果换了其他型号的蓝牙适配器或遥控器，可复制脱敏诊断信息，或将适配文件放进 ~/Library/Application Support/Misay/plugins/ 后重启生效。";
      }
      const compDesc = document.querySelector("#setup-complete-card p");
      if (compDesc) {
        compDesc.textContent = "BlackHole 2ch、蓝牙适配器与遥控器均已就绪，现在即可说话。";
      }
      const quickRow = document.querySelector(".quick-rule-row");
      if (quickRow && quickRow.dataset.platform !== "darwin") {
        quickRow.dataset.platform = "darwin";
        quickRow.replaceChildren(Object.assign(document.createElement("span"), { className: "muted-text", textContent: "常用：" }));
        const macRules = [
          { match: "WeChat", match_type: "process", mode: "auto_input", label: "微信" },
          { match: "IINA", match_type: "process", mode: "window_only", label: "IINA" },
          { match: "bilibili", match_type: "auto", mode: "window_only", label: "B站" },
          { match: "Google Chrome", match_type: "process", mode: "window_only", label: "Chrome" },
          { match: "Orca", match_type: "process", mode: "auto_input", label: "Orca" },
        ];
        macRules.forEach((rule) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "chip-btn";
          b.textContent = `${rule.label} · ${rule.mode === "auto_input" ? "自动聚焦" : "保留方向键"}`;
          b.addEventListener("click", async () => {
            try {
              await upsertFocusRule(rule);
              if (windowsLoadedOnce) await refreshOpenWindows().catch(() => {});
            } catch (err) {
              showToast(`添加规则失败：${err.message}`);
            }
          });
          quickRow.appendChild(b);
        });
      }
    }
  }

  function renderEnvironment(env, vb) {
    const osEl = document.getElementById("env-os-label");
    const chipsEl = document.getElementById("env-chips");
    const micAlert = document.getElementById("env-mic-alert");
    const axAlert = document.getElementById("env-ax-alert");
    if (!env || !osEl || !chipsEl) return;

    const isMac = env.platform === "darwin" || isMacPlatform();
    const form = env.form_factor === "laptop" ? (isMac ? "MacBook" : "笔记本") : (isMac ? (env.model_name || "Mac 桌面") : "台式机");
    osEl.textContent = `${env.os_name || (isMac ? "macOS" : "Windows")} · ${form}`;

    chipsEl.replaceChildren();
    chipsEl.appendChild(makeChip(env.is_admin ? "权限正常" : "权限受限", env.is_admin ? "env-chip-ok" : "env-chip-warn"));
    chipsEl.appendChild(makeChip(vb.speaker_protected ? "原有扬声器已保护" : "扬声器待检查", vb.speaker_protected ? "env-chip-ok" : "env-chip-warn"));
    if (isMac) {
      chipsEl.appendChild(makeChip(env.accessibility_trusted ? "辅助功能已授权" : "辅助功能待开启", env.accessibility_trusted ? "env-chip-ok" : "env-chip-warn"));
    } else {
      chipsEl.appendChild(makeChip(env.mic_privacy_ok !== false ? "麦克风权限正常" : "麦克风权限已关闭", env.mic_privacy_ok !== false ? "env-chip-ok" : "env-chip-warn"));
    }

    if (micAlert) micAlert.hidden = env.mic_privacy_ok !== false;
    if (axAlert) axAlert.hidden = !(isMac && env.accessibility_trusted === false);
  }

  function updateStepperVisual(step1Done, step2Done, step3Done, bleStatus) {
    const states = [
      { n: 1, done: step1Done, sub: step1Done ? "已就绪" : "待安装" },
      { n: 2, done: step2Done, sub: step2Done ? "已就绪" : "待连接" },
      {
        n: 3,
        done: step3Done,
        sub: step3Done
          ? "已连接"
          : (bleStatus === "error"
            ? "连接受阻"
            : (appState?.bond_exists ? "按任意键唤醒" : (bleStatus === "scanning" ? "扫描中…" : "待配对"))),
      },
    ];
    states.forEach((s) => {
      const pill = document.getElementById(`stepper-${s.n}`);
      const icon = document.getElementById(`stepper-icon-${s.n}`);
      const sub = document.getElementById(`stepper-sub-${s.n}`);
      const card = document.getElementById(`wizard-card-${s.n}`);
      const wizNum = document.getElementById(`wiz-num-${s.n}`);
      if (pill) pill.classList.toggle("is-done", s.done);
      if (card) card.classList.toggle("is-done", s.done);
      if (icon) icon.textContent = s.done ? "✓" : String(s.n);
      if (wizNum) wizNum.textContent = s.done ? "✓" : String(s.n);
      if (sub) sub.textContent = s.sub;
    });
    document.getElementById("connector-1-2")?.classList.toggle("is-done", step1Done);
    document.getElementById("connector-2-3")?.classList.toggle("is-done", step2Done);

    // Update live 3-node signal chain
    document.getElementById("chain-node-remote")?.classList.toggle("is-ok", step3Done);
    document.getElementById("chain-link-1")?.classList.toggle("is-ok", step2Done && step3Done);
    document.getElementById("chain-node-misay")?.classList.toggle("is-ok", step1Done || step2Done);
    document.getElementById("chain-link-2")?.classList.toggle("is-ok", step1Done);
    document.getElementById("chain-node-mic")?.classList.toggle("is-ok", step1Done);

    const allDone = step1Done && step2Done && step3Done;
    const compCard = document.getElementById("setup-complete-card");
    if (compCard) compCard.hidden = !allDone;

    const justCompleted1 = !stepDoneSnapshot[1] && step1Done;
    const justCompleted2 = !stepDoneSnapshot[2] && step2Done;
    if (!userPickedStep || justCompleted1 || justCompleted2) {
      if (!step1Done) setExpandedStep(1, false);
      else if (!step2Done) setExpandedStep(2, false);
      else if (!step3Done) setExpandedStep(3, false);
      else setExpandedStep(0, false);
      if (justCompleted1 || justCompleted2) userPickedStep = false;
    }
    stepDoneSnapshot = { 1: step1Done, 2: step2Done, 3: step3Done };
  }

  function computeSetupState() {
    const vb = appState?.vbcable || {};
    const dongles = appState?.dongles || [];
    const ble = appState?.ble || {};
    const bleActive = ["scanning", "connecting", "connected", "recording", "always_on"].includes(ble.status);
    const hasWinusb = dongles.some((d) => d.is_winusb && (d.open_rw_ok || bleActive));
    const step1Done = Boolean(vb.installed);
    const step3Done = CONNECTED_STATUSES.has(ble.status);
    const step2Done = hasWinusb || (step3Done && ble.transport_mode === "corebluetooth_atvv");
    const needsSetup = !(step1Done && step2Done && (step3Done || Boolean(appState?.bond_exists)));
    return { bleActive, hasWinusb, step1Done, step2Done, step3Done, needsSetup };
  }

  function renderSetup() {
    if (!appState) return;
    const vb = appState.vbcable || {};
    const env = appState.environment || {};
    const dongles = appState.dongles || [];
    const ble = appState.ble || {};
    const { bleActive, step1Done, step2Done, step3Done } = computeSetupState();

    renderEnvironment(env, vb);
    updateStepperVisual(step1Done, step2Done, step3Done, ble.status);
    applyPlatformCopy();

    const isMac = isMacPlatform();
    const { effective, preference, actual } = remoteContext();
    const canUseAtvv = effective.voice_protocol === "atvv" || (!actual && preference === "auto");
    const vbBadge = document.getElementById("wiz-vb-badge");
    vbBadge.className = step1Done ? "badge badge-ok" : "badge badge-pending";
    vbBadge.textContent = step1Done ? "已就绪" : "待安装";

    const vbBtn = document.getElementById("btn-install-vbcable");
    if (vbBtn) {
      vbBtn.textContent = step1Done
        ? "重新检查 / 修复"
        : (isMac ? (vb.cached_pkg ? "安装已下载组件" : "一键安装 BlackHole 2ch") : (vb.bundled_zip ? "一键安装 VB-CABLE" : "一键安装 VB-CABLE"));
      vbBtn.className = step1Done ? "btn btn-secondary" : "btn btn-primary";
    }

    const vbGrid = document.getElementById("wiz-vb-details");
    vbGrid.replaceChildren();
    const tiles = [
      { label: "默认扬声器（保持不变）", val: `${vb.default_render?.name || "未检测"}${vb.speaker_protected ? "" : "（请切回音箱）"}` },
      { label: "默认麦克风", val: `${vb.default_capture?.name || "未检测"}${vb.is_default_mic ? " · 已选" : ""}` },
      { label: "声音桥接状态", val: appState.audio_ready ? "运行正常" : (step1Done ? "等待刷新" : "安装后自动开启") },
    ];
    tiles.forEach((t) => {
      const box = document.createElement("div");
      box.className = "mini-status-tile";
      const sp = document.createElement("span");
      sp.textContent = t.label;
      const st = document.createElement("strong");
      st.textContent = t.val;
      box.append(sp, st);
      vbGrid.appendChild(box);
    });

    const btBadge = document.getElementById("wiz-bt-badge");
    btBadge.className = step2Done ? "badge badge-ok" : "badge badge-pending";
    btBadge.textContent = step2Done ? "已就绪" : "待连接";

    const btBanner = document.getElementById("bt-env-banner");
    if (btBanner) {
      const hasRecommendedUsb = dongles.some((d) => d.support_tier === "recommended" && !d.is_builtin_likely);
      const onlyBuiltin = dongles.length > 0 && dongles.every((d) => d.is_builtin_likely);
      const pairedCnt = Number(env.paired_bt_devices_count || 0);
      if (isMac) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-info";
        btBanner.textContent = MAC_BLUETOOTH_HINT;
      } else if (hasRecommendedUsb) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-info";
        btBanner.textContent = "已发现推荐的独立 USB 蓝牙棒，启用后不会影响 Wi-Fi 或有线网络。";
      } else if (onlyBuiltin && !step2Done) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-warn";
        btBanner.textContent = `目前只检测到电脑内置蓝牙${pairedCnt > 0 ? `，且有 ${pairedCnt} 个已配对设备` : ""}。启用后电脑自带蓝牙会暂停（Wi-Fi 不受影响）；平时若要用蓝牙耳机或键鼠，建议另插一个独立 USB 蓝牙棒。`;
      } else if (!dongles.length) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-warn";
        btBanner.textContent = "还没检测到可用的 USB 蓝牙适配器，请插上独立 USB 蓝牙棒后点击「刷新设备列表」。";
      } else {
        btBanner.hidden = true;
      }
    }

    const nonUsbBox = document.getElementById("non-usb-bt-box");
    const nonUsbList = env.non_usb_bluetooth || [];
    if (nonUsbBox) {
      if (nonUsbList.length && !isMac) {
        nonUsbBox.hidden = false;
        nonUsbBox.textContent = `另外检测到 ${nonUsbList.length} 个不支持的内置蓝牙（${nonUsbList.map((x) => x.name).join("、")}），请使用外置 USB 蓝牙棒。`;
      } else {
        nonUsbBox.hidden = true;
      }
    }

    const dList = document.getElementById("dongle-list");
    dList.replaceChildren();
    if (!dongles.length) {
      const empty = document.createElement("div");
      empty.className = "dongle-empty-card";
      empty.innerHTML = '<svg class="usb-float" viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="7" y="10" width="10" height="10" rx="2"></rect><path d="M9 10V5h6v5"></path><line x1="12" y1="20" x2="12" y2="23"></line></svg><span>请插上 USB 蓝牙适配器，插好后点击「刷新设备列表」</span>';
      dList.appendChild(empty);
    } else {
      dongles.forEach((d) => {
        const isCoreBluetooth = d.moniker === "corebluetooth:builtin";
        const isConfiguredTarget = Boolean(appState.config.dongle_instance_id) && d.instance_id.toUpperCase() === appState.config.dongle_instance_id.toUpperCase();
        const isInUseOk = Boolean(appState.config.usb_moniker) && d.is_winusb && (
          isMac
            ? (isConfiguredTarget || String(d.moniker || "").toLowerCase() === String(appState.config.usb_moniker || "").toLowerCase())
            : (d.open_rw_ok || (bleActive && isConfiguredTarget))
        );
        const item = document.createElement("div");
        item.className = `dongle-item ${isInUseOk ? "is-active-winusb" : (d.support_tier === "recommended" ? "is-recommended" : "")}`.trim();

        const top = document.createElement("div");
        top.className = "dongle-top";

        const info = document.createElement("div");
        info.className = "dongle-info";
        const nameRow = document.createElement("div");
        nameRow.className = "dongle-name-row";
        const strong = document.createElement("strong");
        strong.textContent = isCoreBluetooth ? "Mac 内置蓝牙 · ATVV 语音" : d.name;
        nameRow.appendChild(strong);

        const tierBadge = document.createElement("span");
        if (isCoreBluetooth) {
          tierBadge.className = canUseAtvv ? "badge badge-neutral" : "badge badge-pending";
          tierBadge.textContent = canUseAtvv ? "2 / 2 Pro" : "4S 需外接";
        } else if (d.support_tier === "recommended") {
          tierBadge.className = "badge badge-accent";
          tierBadge.textContent = "推荐";
        } else if (d.support_tier === "caution") {
          tierBadge.className = "badge badge-pending";
          tierBadge.textContent = d.is_builtin_likely ? "内置 · 慎用" : "需注意";
        } else if (d.support_tier === "not_recommended") {
          tierBadge.className = "badge badge-danger";
          tierBadge.textContent = "不推荐";
        } else {
          tierBadge.className = "badge badge-neutral";
          tierBadge.textContent = "通用";
        }
        nameRow.appendChild(tierBadge);

        const sub = document.createElement("div");
        sub.className = "dongle-sub";
        const drvTxt = isMac
          ? (isInUseOk ? "已启用 · 不影响原蓝牙" : "可点击启用")
          : (d.is_winusb
            ? (isInUseOk ? "Misay 已启用" : (isConfiguredTarget ? "需要重启接口" : "已被其他程序占用"))
            : "原厂蓝牙状态，未由 Misay 启用");
        sub.textContent = `${d.is_builtin_likely ? "电脑内置蓝牙" : "独立 USB 蓝牙棒"} · ${drvTxt}`;
        info.append(nameRow, sub);

        const act = document.createElement("button");
        act.type = "button";
        act.className = isInUseOk
          ? "btn btn-secondary btn-sm"
          : ((d.support_tier === "recommended" && (isMac || !d.is_winusb)) ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm");
        act.textContent = isInUseOk ? "使用中" : "启用";
        act.disabled = isInUseOk || d.is_disabled;
        act.addEventListener("click", async () => {
          const ok = isMac
            ? await askConfirm("启用蓝牙适配器", `将使用「${d.name}」连接小米遥控器，不会影响你的 Wi-Fi 或现有蓝牙外设。`, "确认启用")
            : await askConfirm(
              "启用蓝牙适配器",
              `将把「${d.name}」交由 Misay 专用于连接小米遥控器${
                d.is_builtin_likely
                  ? `\n\n注意：这是电脑内置蓝牙，启用后系统自带蓝牙会暂停${Number(env.paired_bt_devices_count || 0) > 0 ? `，${Number(env.paired_bt_devices_count || 0)} 个已配对设备会断开` : ""}（Wi-Fi 不受影响）。`
                  : "（不会影响 Wi-Fi 和有线网络，随时可一键恢复）。"
              }`,
              "确认启用"
            );
          if (!ok) return;
          resetProgress();
          setProgressBusy(true, "正在配置蓝牙适配器…");
          try {
            await api("/api/setup/winusb-takeover", {
              method: "POST",
              body: JSON.stringify({ instance_id: d.instance_id }),
            });
          } catch (err) {
            setProgressBusy(false, "配置未完成");
            showToast(`操作失败：${err.message}`);
          }
        });

        const mainGroup = document.createElement("div");
        mainGroup.className = "dongle-item-main";
        top.append(info, act);
        mainGroup.appendChild(top);

        if (d.caution_reason && !isInUseOk) {
          const cBox = document.createElement("div");
          cBox.className = "dongle-caution";
          cBox.textContent = isCoreBluetooth ? "2 / 2 Pro 可使用内置蓝牙收音。4S 或完整 13 键映射需独立 USB 蓝牙棒。" : d.caution_reason;
          mainGroup.appendChild(cBox);
        }

        const tech = document.createElement("details");
        tech.className = "dongle-tech";
        const sum = document.createElement("summary");
        sum.textContent = "技术详情";
        const tb = document.createElement("div");
        tb.className = "dongle-tech-body mono";
        tb.textContent = `VID:PID=${(d.vid || "—").toUpperCase()}:${(d.pid || "—").toUpperCase()} · ${d.instance_id} · INF=${d.inf || "—"} · SVC=${d.service || "—"}`;
        tech.append(sum, tb);
        item.append(mainGroup, tech);

        dList.appendChild(item);
      });
    }

    const fwEl = document.getElementById("wiz-fw-details");
    if (fwEl) {
      const fw = appState.firmware || {};
      const files = fw.files || [];
      if (files.length) {
        fwEl.textContent = `已准备 ${files.length} 个启动文件：${files.slice(0, 3).map((f) => f.name).join("、")}${files.length > 3 ? " 等" : ""}`;
      } else {
        fwEl.textContent = "尚未准备启动文件（启用适配器时会自动尝试获取）。";
      }
    }

    const pairBadge = document.getElementById("wiz-pair-badge");
    pairBadge.className = step3Done ? "badge badge-ok" : (ble.status === "scanning" ? "badge badge-accent" : "badge badge-pending");
    pairBadge.textContent = step3Done ? "已连接" : (appState.bond_exists ? "已配对（待唤醒）" : (ble.status === "scanning" ? "扫描中…" : "未配对"));
    document.getElementById("wiz-pair-details").textContent =
      `状态：${STATUS_TEXT[ble.status] || ble.status} · 配对记录：${appState.bond_exists ? "已保存" : "无"}`;

    const repoLink = document.getElementById("link-github-repo");
    if (repoLink && appState.repo_url) repoLink.href = appState.repo_url;

    const plgEl = document.getElementById("plugins-summary");
    if (plgEl && appState.plugins) {
      const fw = (appState.plugins.firmware || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const rm = (appState.plugins.remotes || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const errs = appState.plugins.errors || [];
      plgEl.textContent = `适配器扩展：${fw || "无"} ｜ 遥控器扩展：${rm || "无"}${errs.length ? ` ｜ 异常 ${errs.length} 个` : ""}`;
    }
  }

  // ── Focus Rules ──
  const FOCUS_MODE_LABELS = {
    auto_input: "自动聚焦输入框",
    window_only: "保留方向键",
    off: "不干预",
  };
  const FOCUS_MATCH_TYPE_LABELS = {
    auto: "智能匹配",
    process: "应用名",
    title: "窗口标题",
  };

  async function saveFocusRules(rules, msg = "已保存窗口规则") {
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ focus_rules: rules }),
    });
    if (appState && res.state?.config) {
      appState.config.focus_rules = res.state.config.focus_rules || [];
    } else if (appState) {
      appState.config.focus_rules = rules;
    }
    renderFocusRules(true);
    showToast(msg);
  }

  async function upsertFocusRule(rule) {
    const cur = Array.isArray(appState?.config?.focus_rules) ? [...appState.config.focus_rules] : [];
    const targetMatch = String(rule.match || "").trim().toLowerCase();
    const targetType = rule.match_type || "auto";
    if (!targetMatch) return;
    const idx = cur.findIndex(
      (r) => String(r.match || "").trim().toLowerCase() === targetMatch && (r.match_type || "auto") === targetType
    );
    if (idx >= 0) cur[idx] = { ...cur[idx], ...rule };
    else cur.unshift(rule);
    await saveFocusRules(cur, `已设置「${rule.label || rule.match}」`);
  }

  function renderFocusRules(force = false) {
    if (!appState) return;
    const tbody = document.getElementById("focus-rules-tbody");
    if (!tbody) return;
    const rules = Array.isArray(appState.config.focus_rules) ? appState.config.focus_rules : [];
    const snap = JSON.stringify(rules);
    if (!force && snap === lastFocusRulesJson) return;
    lastFocusRulesJson = snap;
    tbody.replaceChildren();

    if (!rules.length) {
      const tr = document.createElement("tr");
      tr.style.display = "block";
      const td = document.createElement("td");
      td.className = "empty-state";
      td.textContent = "还没有自定义规则，可以从左侧选一个正在打开的窗口开始。";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rules.forEach((rule, idx) => {
      const tr = document.createElement("tr");

      const tdMatch = document.createElement("td");
      const strong = document.createElement("strong");
      strong.style.fontSize = "13px";
      strong.textContent = rule.label ? `${rule.label} (${rule.match})` : rule.match;
      tdMatch.appendChild(strong);

      const tdType = document.createElement("td");
      const tag = document.createElement("span");
      tag.className = "badge badge-neutral";
      tag.textContent = FOCUS_MATCH_TYPE_LABELS[rule.match_type || "auto"] || "智能匹配";
      tdType.appendChild(tag);

      const tdMode = document.createElement("td");
      const sel = document.createElement("select");
      sel.className = "select-input";
      sel.setAttribute("aria-label", `${rule.match} 聚焦策略`);
      Object.entries(FOCUS_MODE_LABELS).forEach(([k, label]) => {
        const o = document.createElement("option");
        o.value = k;
        o.textContent = label;
        if (rule.mode === k) o.selected = true;
        sel.appendChild(o);
      });
      sel.addEventListener("change", async () => {
        const next = rules.map((r, i) => (i === idx ? { ...r, mode: sel.value } : r));
        try {
          await saveFocusRules(next, `已更新「${rule.label || rule.match}」`);
        } catch (err) {
          showToast(`更新失败：${err.message}`);
          renderFocusRules(true);
        }
      });
      tdMode.appendChild(sel);

      const tdAct = document.createElement("td");
      const del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-ghost btn-sm";
      del.style.color = "var(--err-text)";
      del.textContent = "删除";
      del.addEventListener("click", async () => {
        const next = rules.filter((_, i) => i !== idx);
        try {
          await saveFocusRules(next, `已删除「${rule.label || rule.match}」`);
        } catch (err) {
          showToast(`删除失败：${err.message}`);
        }
      });
      tdAct.appendChild(del);

      tr.append(tdMatch, tdType, tdMode, tdAct);
      tbody.appendChild(tr);
    });
  }

  async function refreshOpenWindows() {
    const box = document.getElementById("open-windows-list");
    if (!box) return;
    const r = await api("/api/windows");
    const wins = Array.isArray(r.windows) ? r.windows : [];
    box.replaceChildren();
    if (!wins.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "暂未发现其他打开的窗口";
      box.appendChild(empty);
      return;
    }
    wins.forEach((w) => {
      const row = document.createElement("div");
      row.className = "open-window-item";

      const top = document.createElement("div");
      top.className = "open-window-top";
      const avatar = document.createElement("span");
      avatar.className = "app-avatar";
      avatar.style.background = hashColor(w.process || w.title);
      avatar.textContent = (w.process || w.title || "?").replace(/\.exe$/i, "").slice(0, 1).toUpperCase();

      const info = document.createElement("div");
      info.className = "open-window-info";
      const t = document.createElement("strong");
      t.textContent = w.title || w.process || "未命名窗口";
      const sub = document.createElement("span");
      sub.className = "muted-text";
      sub.textContent = `${w.process || "未知应用"}${w.minimized ? " · 已最小化" : ""}`;
      info.append(t, sub);
      top.append(avatar, info);

      const bottom = document.createElement("div");
      bottom.className = "open-window-bottom";
      const badge = document.createElement("span");
      badge.className = `badge ${w.mode === "auto_input" ? "badge-accent" : (w.mode === "off" ? "badge-neutral" : "badge-pending")}`;
      badge.textContent = FOCUS_MODE_LABELS[w.mode] || w.mode;

      const sel = document.createElement("select");
      sel.className = "select-input open-window-select";
      sel.setAttribute("aria-label", `为 ${w.process || w.title} 设置规则`);
      const ph = document.createElement("option");
      ph.value = "";
      ph.textContent = "设为规则…";
      sel.appendChild(ph);
      Object.entries(FOCUS_MODE_LABELS).forEach(([k, label]) => {
        const o = document.createElement("option");
        o.value = k;
        o.textContent = label;
        sel.appendChild(o);
      });
      sel.addEventListener("change", async () => {
        const mode = sel.value;
        sel.value = "";
        if (!mode) return;
        const useProc = Boolean(w.process);
        try {
          await upsertFocusRule({
            match: useProc ? w.process : (w.title || "").slice(0, 40),
            match_type: useProc ? "process" : "title",
            mode,
            label: (w.title || w.process || "").slice(0, 20),
          });
          await refreshOpenWindows();
        } catch (err) {
          showToast(`添加规则失败：${err.message}`);
        }
      });

      bottom.append(badge, sel);
      row.append(top, bottom);
      box.appendChild(row);
    });
  }

  // ── Render Live State ──
  function renderLiveState() {
    if (!appState) return;
    const vChip = document.getElementById("version-chip");
    if (vChip && appState.version) vChip.textContent = `v${appState.version}`;

    const ble = appState.ble || {};
    const status = ble.status || "unconfigured";
    const pill = document.getElementById("conn-pill");
    if (pill) {
      pill.className = `status-pill status-${status}`;
      pill.title = ble.last_error || STATUS_TEXT[status] || status;
    }
    const connText = document.getElementById("conn-text");
    if (connText) connText.textContent = STATUS_TEXT[status] || status;

    renderRemoteViews();
    const batWrap = document.getElementById("battery-pill");
    const power = document.getElementById("battery-power");
    const connected = CONNECTED_STATUSES.has(status);
    const knownBattery = connected && Number.isFinite(ble.battery_pct);
    const pct = knownBattery ? Math.max(0, Math.min(100, ble.battery_pct)) : null;
    const charging = connected && ble.power_state === "charging";
    const external = connected && ble.power_state === "external_power";
    const powerText = charging ? "充电中" : external ? "外接供电" : "";
    batWrap.hidden = pct === null && !powerText;
    batWrap.classList.toggle("is-charging", charging);
    batWrap.classList.toggle("is-low", !powerText && pct !== null && pct <= 20 && pct > 10);
    batWrap.classList.toggle("is-critical", !powerText && pct !== null && pct <= 10);
    batWrap.querySelector(".bat-bars").hidden = pct === null;
    document.getElementById("battery-text").hidden = pct === null;
    setText("battery-text", pct === null ? "" : `${pct}%`);
    power.hidden = !powerText;
    setText("battery-power-text", powerText);
    const batBars = batWrap.querySelectorAll(".bat-bar");
    const filledBars = pct === null || !batBars.length ? 0 : Math.ceil((pct * batBars.length) / 100);
    batBars.forEach((bar, i) => {
      bar.classList.toggle("is-filled", i < filledBars);
    });

    const liveTag = document.getElementById("live-micro-tag");
    if (liveTag) liveTag.hidden = !(status === "recording" || status === "always_on");

    const { needsSetup } = computeSetupState();
    appState.needs_setup = needsSetup;
    const setupDot = document.getElementById("tab-setup-dot");
    if (setupDot) setupDot.hidden = !needsSetup;
    const reminder = document.getElementById("setup-reminder-banner");
    if (reminder) reminder.hidden = !needsSetup;

    const emptyHint = document.getElementById("vu-empty-hint");
    if (emptyHint) emptyHint.hidden = status !== "unconfigured";

    const showBleErr = status === "error" && Boolean(ble.last_error);
    const bleErrBanner = document.getElementById("ble-error-banner");
    const bleErrText = document.getElementById("ble-error-text");
    const pairErrBanner = document.getElementById("wiz-pair-error-banner");
    const pairErrText = document.getElementById("wiz-pair-error-text");
    if (bleErrBanner) bleErrBanner.hidden = !showBleErr;
    if (bleErrText) bleErrText.textContent = showBleErr ? ble.last_error : "";
    if (pairErrBanner) pairErrBanner.hidden = !showBleErr;
    if (pairErrText) pairErrText.textContent = showBleErr ? ble.last_error : "";

    const framesEl = document.getElementById("stat-frames");
    if (framesEl) framesEl.textContent = Number(ble.frames_total || 0).toLocaleString();
    const dropsEl = document.getElementById("stat-drops");
    if (dropsEl) {
      const drops = Number(ble.drops_total || 0);
      dropsEl.textContent = String(drops);
      dropsEl.classList.toggle("is-warn", drops > 0);
    }
    const presetEl = document.getElementById("stat-preset");
    if (presetEl) {
      presetEl.textContent = (appState.active_preset?.short_label || appState.active_preset?.label || "—").replace(/\s*\(.*?\)\s*$/, "");
    }

    const audioDev = document.getElementById("audio-dev-label");
    if (audioDev) {
      const labelTxt = appState.audio_ready
        ? appState.audio_device
        : "尚未安装（完成连接向导第 1 步即可）";
      audioDev.textContent = labelTxt;
      audioDev.title = labelTxt;
    }
    const audioPill = document.getElementById("audio-ready-pill");
    if (audioPill) {
      audioPill.className = appState.audio_ready ? "badge badge-ok" : "badge badge-warn";
      audioPill.textContent = appState.audio_ready ? "已就绪" : "待安装";
    }

    const gain = Number(appState.config.audio_gain ?? 1.2);
    const gainEl = document.getElementById("slider-gain");
    if (gainEl) {
      gainEl.value = String(gain);
      syncSliderPct(gainEl);
    }
    document.getElementById("gain-value").textContent = `${gain.toFixed(1)}x`;

    const tail = appState.config.voice_tail_ms ?? appState.active_preset?.tail_ms ?? 250;
    const tailEl = document.getElementById("slider-tail");
    if (tailEl) {
      tailEl.value = String(tail);
      syncSliderPct(tailEl);
    }
    document.getElementById("tail-value").textContent = `${tail} ms`;

    document.getElementById("chk-keymap").checked = Boolean(appState.config.enable_key_mapping);
    const chkAutoFocus = document.getElementById("chk-auto-focus");
    if (chkAutoFocus) chkAutoFocus.checked = appState.config.auto_focus_after_switch !== false;
    document.getElementById("chk-autostart").checked = Boolean(appState.autostart);

    renderMicModes();
    renderAcousticGestures();
    renderDopplerRadar();
    renderAirMouse();
    renderPresets();
    if (!recordingTarget) renderMappings();
    renderFocusRules();
    renderSetup();
  }

  // ── Semantic Air-Mouse ──
  const AM_LAYER_FALLBACK = {
    semantic: {
      label: "语义磁吸",
      short_label: "磁吸",
      desc: "扫描按钮/链接/输入框，按方向键瞬移到目标中心",
    },
    quad: {
      label: "四象限二分",
      short_label: "二分",
      desc: "十字框每次缩小一半，4～5 次命中 4K 屏任意像素",
    },
    glide: {
      label: "惯性微调",
      short_label: "微调",
      desc: "短按精调像素，长按加速平滑滑屏与拖拽",
    },
  };
  const AM_LAYER_ICONS = {
    semantic: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"></circle><path d="M5 12H2M22 12h-3M12 5V2M12 22v-3"></path><circle cx="12" cy="12" r="7.5" stroke-dasharray="3 3"></circle></svg>',
    quad: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"></rect><line x1="12" y1="3" x2="12" y2="21"></line><line x1="3" y1="12" x2="21" y2="12"></line></svg>',
    glide: '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3l14 9-6 1.5L9.5 19z"></path></svg>',
  };

  async function saveAirMouse(patch, toastMsg = "") {
    const cur = appState?.config?.air_mouse || {};
    const next = { ...cur, ...patch };
    const res = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({ air_mouse: next }),
    });
    if (appState && res.state?.config?.air_mouse) {
      appState.config.air_mouse = res.state.config.air_mouse;
    } else if (appState) {
      appState.config.air_mouse = next;
    }
    if (appState && res.state?.air_mouse_state) {
      appState.air_mouse_state = res.state.air_mouse_state;
    }
    renderAirMouse();
    if (toastMsg) showToast(toastMsg);
  }

  function renderAirMouse() {
    if (!appState) return;
    const cfg = appState.config?.air_mouse || {
      default_layer: "semantic",
      glide_speed: 1.0,
      nudge_px: 12,
      scroll_step: 3,
      show_overlay: true,
      auto_exit_seconds: 120,
      back_exits: true,
    };
    const st = appState.air_mouse_state || {};
    const metaMap = appState.air_mouse_meta || AM_LAYER_FALLBACK;
    const curLayer = st.active ? (st.layer || cfg.default_layer || "semantic") : (cfg.default_layer || "semantic");
    const layerLabel = metaMap[curLayer]?.label || curLayer;
    const layerShort = metaMap[curLayer]?.short_label || layerLabel;

    const dockPill = document.getElementById("dock-airmouse-pill");
    const dockTxt = document.getElementById("dock-airmouse-text");
    if (dockPill) {
      dockPill.hidden = !st.active;
      dockPill.classList.toggle("is-dragging", Boolean(st.dragging));
      if (dockTxt) {
        dockTxt.textContent = st.dragging ? "虚空鼠 · 拖拽中" : `虚空鼠 · ${layerShort}`;
      }
    }

    const chkActive = document.getElementById("chk-am-active");
    if (chkActive) chkActive.checked = Boolean(st.active);

    const badge = document.getElementById("am-status-badge");
    if (badge) {
      if (st.active && st.dragging) {
        badge.className = "badge badge-ok";
        badge.textContent = "拖拽锁定中";
      } else if (st.active) {
        badge.className = "badge badge-accent";
        badge.textContent = `运行中 · ${layerLabel}`;
      } else {
        badge.className = "badge badge-neutral";
        badge.textContent = "未开启";
      }
    }

    const sumEl = document.getElementById("am-target-summary");
    if (sumEl && st.active) {
      sumEl.textContent = st.target_name
        ? `当前锁定：${st.target_name}`
        : (st.target_count > 0 ? `已识别 ${st.target_count} 个可交互控件` : (st.hint || "已激活，按方向键移动"));
    }

    const grid = document.getElementById("am-layer-grid");
    if (grid) {
      grid.replaceChildren();
      ["semantic", "quad", "glide"].forEach((lk) => {
        const meta = metaMap[lk] || AM_LAYER_FALLBACK[lk];
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "mode-card";
        btn.setAttribute("aria-pressed", String(curLayer === lk));

        const iconBox = document.createElement("span");
        iconBox.className = "mode-icon-box";
        iconBox.setAttribute("aria-hidden", "true");
        iconBox.innerHTML = AM_LAYER_ICONS[lk] || AM_LAYER_ICONS.semantic;

        const copyEl = document.createElement("span");
        copyEl.className = "mode-copy";
        const title = document.createElement("strong");
        title.textContent = meta.label;
        const desc = document.createElement("span");
        desc.textContent = meta.desc;
        copyEl.append(title, desc);

        btn.append(iconBox, copyEl, makeCheckBadge());
        btn.addEventListener("click", async () => {
          try {
            await saveAirMouse({ default_layer: lk });
            if (appState?.air_mouse_state?.active) {
              const r = await api("/api/air-mouse/control", {
                method: "POST",
                body: JSON.stringify({ action: "set_layer", layer: lk }),
              });
              if (r.air_mouse_state) appState.air_mouse_state = r.air_mouse_state;
              renderAirMouse();
            }
            showToast(`已切换虚空鼠图层为「${meta.label}」`);
          } catch (err) {
            showToast(`切换失败：${err.message}`);
          }
        });
        grid.appendChild(btn);
      });
    }

    const speed = Number(cfg.glide_speed ?? 1.0);
    const speedEl = document.getElementById("slider-am-speed");
    if (speedEl) {
      speedEl.value = String(speed);
      syncSliderPct(speedEl);
    }
    const speedVal = document.getElementById("am-speed-val");
    if (speedVal) speedVal.textContent = `${speed.toFixed(1)}x`;

    const nudge = Number(cfg.nudge_px ?? 12);
    const nudgeEl = document.getElementById("slider-am-nudge");
    if (nudgeEl) {
      nudgeEl.value = String(nudge);
      syncSliderPct(nudgeEl);
    }
    const nudgeVal = document.getElementById("am-nudge-val");
    if (nudgeVal) nudgeVal.textContent = `${nudge} px`;

    const scroll = Number(cfg.scroll_step ?? 3);
    const scrollEl = document.getElementById("slider-am-scroll");
    if (scrollEl) {
      scrollEl.value = String(scroll);
      syncSliderPct(scrollEl);
    }
    const scrollVal = document.getElementById("am-scroll-val");
    if (scrollVal) scrollVal.textContent = `${scroll} 格`;

    const timeout = Number(cfg.auto_exit_seconds ?? 120);
    const timeoutEl = document.getElementById("slider-am-timeout");
    if (timeoutEl) {
      timeoutEl.value = String(timeout);
      syncSliderPct(timeoutEl);
    }
    const timeoutVal = document.getElementById("am-timeout-val");
    if (timeoutVal) timeoutVal.textContent = timeout === 0 ? "永不" : `${timeout} 秒`;

    const chkOverlay = document.getElementById("chk-am-overlay");
    if (chkOverlay) chkOverlay.checked = cfg.show_overlay !== false;
    const chkBack = document.getElementById("chk-am-back-exits");
    if (chkBack) chkBack.checked = cfg.back_exits !== false;
  }

  document.getElementById("chk-am-active")?.addEventListener("change", async (e) => {
    const on = Boolean(e.target.checked);
    try {
      const r = await api("/api/air-mouse/control", {
        method: "POST",
        body: JSON.stringify({ action: on ? "enter" : "exit" }),
      });
      if (appState && r.air_mouse_state) appState.air_mouse_state = r.air_mouse_state;
      renderAirMouse();
      showToast(on ? "已进入语义虚空鼠模式" : "已退出语义虚空鼠模式");
    } catch (err) {
      e.target.checked = !on;
      showToast(`切换失败：${err.message}`);
    }
  });

  document.getElementById("btn-am-scan")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/air-mouse/targets");
      const sumEl = document.getElementById("am-target-summary");
      if (sumEl) {
        sumEl.textContent = r.count > 0
          ? `当前前台窗口共发现 ${r.count} 个可交互控件`
          : "当前前台窗口暂无语义控件（可改用四象限二分）";
      }
      showToast(`扫描完成：${r.count || 0} 个控件`);
    } catch (err) {
      showToast(`扫描失败：${err.message}`);
    }
  });

  document.getElementById("slider-am-speed")?.addEventListener("input", (e) => {
    const el = document.getElementById("am-speed-val");
    if (el) el.textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-am-speed")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ glide_speed: Number(e.target.value) });
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("slider-am-nudge")?.addEventListener("input", (e) => {
    const el = document.getElementById("am-nudge-val");
    if (el) el.textContent = `${e.target.value} px`;
  });
  document.getElementById("slider-am-nudge")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ nudge_px: Number(e.target.value) });
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("slider-am-scroll")?.addEventListener("input", (e) => {
    const el = document.getElementById("am-scroll-val");
    if (el) el.textContent = `${e.target.value} 格`;
  });
  document.getElementById("slider-am-scroll")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ scroll_step: Number(e.target.value) });
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("slider-am-timeout")?.addEventListener("input", (e) => {
    const v = Number(e.target.value);
    const el = document.getElementById("am-timeout-val");
    if (el) el.textContent = v === 0 ? "永不" : `${v} 秒`;
  });
  document.getElementById("slider-am-timeout")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ auto_exit_seconds: Number(e.target.value) });
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("chk-am-overlay")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ show_overlay: Boolean(e.target.checked) });
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("chk-am-back-exits")?.addEventListener("change", async (e) => {
    try {
      await saveAirMouse({ back_exits: Boolean(e.target.checked) });
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("btn-am-bind-doubletap")?.addEventListener("click", async () => {
    try {
      await saveAcousticGestures(
        { enabled: true, actions: { double_tap: ["mouse:toggle"] } },
        "已绑定「轻敲两下」开关语义虚空鼠，并开启敲击感应"
      );
    } catch (err) {
      showToast(`绑定失败：${err.message}`);
    }
  });

  document.getElementById("btn-am-bind-power")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/mappings", {
        method: "POST",
        body: JSON.stringify({ token: "kbd:0x66", keys: ["mouse:toggle"] }),
      });
      if (appState) {
        appState.config.button_mappings = r.button_mappings;
        if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
      }
      renderMappings();
      showToast("已绑定「电源键」开关语义虚空鼠");
    } catch (err) {
      showToast(`绑定失败：${err.message}`);
    }
  });

  // ── Progress Console Helpers ──
  function resetProgress() {
    const box = document.getElementById("setup-progress-box");
    const pre = document.getElementById("setup-progress-text");
    box.hidden = false;
    pre.textContent = "";
  }

  function setProgressBusy(busy, title) {
    const sp = document.getElementById("setup-progress-spinner");
    const tt = document.getElementById("setup-progress-title");
    if (sp) sp.hidden = !busy;
    if (tt && title) tt.textContent = title;
  }

  function appendProgress(line) {
    const box = document.getElementById("setup-progress-box");
    const pre = document.getElementById("setup-progress-text");
    box.hidden = false;
    pre.textContent += (pre.textContent ? "\n" : "") + line;
    pre.scrollTop = pre.scrollHeight;
  }

  // ── Shortcut Recording ──
  async function startRecording(target) {
    recordingTarget = target;
    recordedCombo = [];
    try {
      await api("/api/recording-keys", { method: "POST", body: JSON.stringify({ paused: true }) });
    } catch {}
    if (target.type === "custom_voice") {
      const btn = document.getElementById("cv-record-btn");
      btn.className = "btn btn-recording";
      btn.textContent = "按键中… (Esc 取消)";
    } else {
      renderMappings();
    }
  }

  async function stopRecording(save) {
    const target = recordingTarget;
    recordingTarget = null;
    try {
      await api("/api/recording-keys", { method: "POST", body: JSON.stringify({ paused: false }) });
    } catch {}
    if (!target) return;

    if (target.type === "custom_voice") {
      const btn = document.getElementById("cv-record-btn");
      btn.className = "btn btn-secondary";
      btn.textContent = "点击录制";
      if (save && recordedCombo.length) {
        customDraftKeys = [...recordedCombo];
        renderKbdGroup(document.getElementById("cv-keys-preview"), customDraftKeys);
      }
    } else {
      if (save && recordedCombo.length) {
        try {
          const r = await api("/api/mappings", {
            method: "POST",
            body: JSON.stringify({ token: target.token, keys: recordedCombo }),
          });
          appState.config.button_mappings = r.button_mappings;
          if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
          showToast(`已设置：${BUTTON_LABELS[target.token] || target.token} → ${formatKeysPlain(recordedCombo)}`);
        } catch (err) {
          showToast(`保存失败：${err.message}`);
        }
      }
      renderMappings();
    }
    recordedCombo = [];
  }

  window.addEventListener("keydown", (e) => {
    if (!recordingTarget) return;
    if (e.code === "Tab" && recordedCombo.length === 0) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.code === "Escape" && recordedCombo.length === 0) {
      stopRecording(false);
      return;
    }
    const key = codeToMisayKey(e.code);
    if (!key) return;
    if (!recordedCombo.includes(key)) recordedCombo.push(key);
    if (recordingTarget.type === "custom_voice") {
      renderKbdGroup(document.getElementById("cv-keys-preview"), recordedCombo);
    } else {
      const preview = document.getElementById("recording-live-preview");
      if (preview) preview.textContent = formatKeysPlain(recordedCombo);
    }
  }, true);

  window.addEventListener("keyup", (e) => {
    if (!recordingTarget) return;
    if (e.code === "Tab" && recordedCombo.length === 0) return;
    e.preventDefault();
    e.stopPropagation();
    if (recordedCombo.length > 0) stopRecording(true);
  }, true);

  window.addEventListener("blur", () => {
    if (recordingTarget) stopRecording(false);
  });

  window.addEventListener("pagehide", () => {
    if (recordingTarget && navigator.sendBeacon) {
      navigator.sendBeacon(
        `/api/recording-keys?token=${encodeURIComponent(TOKEN)}`,
        new Blob([JSON.stringify({ paused: false })], { type: "application/json" })
      );
    }
  });

  // ── Control Event Wiring ──
  document.getElementById("btn-reconnect")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.classList.remove("is-spinning");
    void btn.offsetWidth;
    btn.classList.add("is-spinning");
    setTimeout(() => btn.classList.remove("is-spinning"), 620);
    try {
      await api("/api/actions/reconnect", { method: "POST" });
      showToast("正在重新连接遥控器");
    } catch (err) {
      showToast(`重连失败：${err.message}`);
    }
  });
  document.getElementById("btn-ble-error-retry")?.addEventListener("click", () => {
    document.getElementById("btn-reconnect").click();
  });
  document.getElementById("btn-pair-reconnect")?.addEventListener("click", async () => {
    try {
      await api("/api/actions/reconnect", { method: "POST" });
      showToast("正在扫描并连接遥控器");
    } catch (err) {
      showToast(`重连失败：${err.message}`);
    }
  });

  document.getElementById("btn-test-tone")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    try {
      await api("/api/actions/test-tone", { method: "POST" });
      testToneStartMs = performance.now();
      btn.classList.add("is-playing-tone");
      showToast("正在播放 1 秒试音");
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("btn-wiz-test-mic")?.addEventListener("click", () => {
    document.getElementById("btn-test-tone").click();
  });
  document.getElementById("btn-wiz1-test-mic")?.addEventListener("click", () => {
    document.getElementById("btn-test-tone").click();
  });

  document.getElementById("btn-set-default-mic")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/actions/set-default-mic", { method: "POST" });
      appState.vbcable = r.vbcable;
      renderSetup();
      showToast(isMacPlatform() ? "已将 BlackHole 2ch 设为默认麦克风" : "已将 CABLE Output 设为默认麦克风");
    } catch (err) {
      showToast(err.message);
    }
  });
  document.getElementById("btn-wiz-set-mic")?.addEventListener("click", () => {
    document.getElementById("btn-set-default-mic").click();
  });

  document.getElementById("btn-open-mic-privacy")?.addEventListener("click", async () => {
    try {
      await api("/api/actions/open-mic-privacy", { method: "POST" });
      showToast("已打开系统麦克风权限设置");
    } catch (err) {
      showToast(`打开设置失败：${err.message}`);
    }
  });

  document.getElementById("btn-open-accessibility")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/actions/open-accessibility", { method: "POST" });
      showToast(r.accessibility_trusted ? "辅助功能权限已开启" : "请在系统设置中勾选 Misay");
    } catch (err) {
      showToast(`打开设置失败：${err.message}`);
    }
  });

  document.getElementById("slider-gain")?.addEventListener("input", (e) => {
    document.getElementById("gain-value").textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-gain")?.addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ audio_gain: Number(e.target.value) }) });
    } catch (err) {
      showToast(`保存音量失败：${err.message}`);
    }
  });

  document.getElementById("slider-tail")?.addEventListener("input", (e) => {
    document.getElementById("tail-value").textContent = `${e.target.value} ms`;
  });
  document.getElementById("slider-tail")?.addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ voice_tail_ms: Number(e.target.value) }) });
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("chk-keymap")?.addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ enable_key_mapping: e.target.checked }) });
      showToast(e.target.checked ? "已开启遥控器快捷键" : "已暂停遥控器快捷键");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`切换失败：${err.message}`);
    }
  });

  document.getElementById("chk-auto-focus")?.addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ auto_focus_after_switch: e.target.checked }) });
      showToast(e.target.checked ? "已开启切换窗口后自动聚焦输入框" : "已关闭切换后自动聚焦输入框");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`切换失败：${err.message}`);
    }
  });

  document.getElementById("chk-autostart")?.addEventListener("change", async (e) => {
    try {
      const r = await api("/api/actions/autostart", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) });
      e.target.checked = r.autostart;
      showToast(r.autostart ? "已开启开机自动启动" : "已关闭开机自动启动");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`设置失败：${err.message}`);
    }
  });

  document.getElementById("chk-ag-enabled")?.addEventListener("change", async (e) => {
    const on = Boolean(e.target.checked);
    try {
      await saveAcousticGestures(
        { enabled: on },
        on ? "已开启敲击与吹气（待机不输出底噪）" : "已关闭敲击与吹气"
      );
    } catch (err) {
      e.target.checked = !on;
      showToast(`切换失败：${err.message}`);
    }
  });

  document.getElementById("slider-ag-sens")?.addEventListener("input", (e) => {
    const el = document.getElementById("ag-sens-val");
    if (el) el.textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-ag-sens")?.addEventListener("change", async (e) => {
    try {
      await saveAcousticGestures({ sensitivity: Number(e.target.value) });
    } catch (err) {
      showToast(`保存灵敏度失败：${err.message}`);
    }
  });

  document.getElementById("slider-ag-cooldown")?.addEventListener("input", (e) => {
    const el = document.getElementById("ag-cooldown-val");
    if (el) el.textContent = `${(Number(e.target.value) / 1000).toFixed(1)} 秒`;
  });
  document.getElementById("slider-ag-cooldown")?.addEventListener("change", async (e) => {
    try {
      await saveAcousticGestures({ cooldown_ms: Number(e.target.value) });
    } catch (err) {
      showToast(`保存间隔失败：${err.message}`);
    }
  });

  document.getElementById("chk-ag-suppress")?.addEventListener("change", async (e) => {
    try {
      await saveAcousticGestures({ suppress_during_voice: Boolean(e.target.checked) });
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("btn-ag-local-mic")?.addEventListener("click", async () => {
    const activeNow = Boolean(appState?.acoustic_gesture_state?.local_mic_active);
    const dryRun = Boolean(document.getElementById("chk-ag-dry-run")?.checked);
    try {
      const r = await api("/api/acoustic-gestures/local-mic", {
        method: "POST",
        body: JSON.stringify({ active: !activeNow, dry_run: dryRun }),
      });
      if (appState) {
        appState.acoustic_gesture_state = {
          ...(appState.acoustic_gesture_state || {}),
          local_mic_active: Boolean(r.active),
          local_mic_dry_run: Boolean(dryRun),
        };
      }
      renderAcousticGestures(true);
      showToast(r.active ? "已开启试玩，轻敲桌子 2～4 下或对麦吹气试试" : "已停止电脑麦克风试玩");
    } catch (err) {
      showToast(`启动试玩失败：${err.message}`);
    }
  });

  document.getElementById("slider-dp-sens")?.addEventListener("input", (e) => {
    const el = document.getElementById("dp-sens-val");
    if (el) el.textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-dp-sens")?.addEventListener("change", async (e) => {
    try {
      await saveDopplerRadar({ sensitivity: Number(e.target.value) });
    } catch (err) {
      showToast(`保存雷达灵敏度失败：${err.message}`);
    }
  });

  document.getElementById("slider-dp-cooldown")?.addEventListener("input", (e) => {
    const el = document.getElementById("dp-cooldown-val");
    if (el) el.textContent = `${(Number(e.target.value) / 1000).toFixed(1)} 秒`;
  });
  document.getElementById("slider-dp-cooldown")?.addEventListener("change", async (e) => {
    try {
      await saveDopplerRadar({ cooldown_ms: Number(e.target.value) });
    } catch (err) {
      showToast(`保存防连触间隔失败：${err.message}`);
    }
  });

  document.getElementById("slider-dp-amp")?.addEventListener("input", (e) => {
    const el = document.getElementById("dp-amp-val");
    if (el) el.textContent = `${Math.round(Number(e.target.value) * 100)}%`;
  });
  document.getElementById("slider-dp-amp")?.addEventListener("change", async (e) => {
    try {
      await saveDopplerRadar({ amplitude: Number(e.target.value) });
    } catch (err) {
      showToast(`保存发射强度失败：${err.message}`);
    }
  });

  document.getElementById("sel-dp-output")?.addEventListener("change", async (e) => {
    try {
      await saveDopplerRadar({ output_device: e.target.value || "auto" }, "已更新雷达发声扬声器");
    } catch (err) {
      showToast(`保存扬声器失败：${err.message}`);
    }
  });
  document.getElementById("sel-dp-input")?.addEventListener("change", async (e) => {
    try {
      await saveDopplerRadar({ input_device: e.target.value || "auto" }, "已更新雷达接收麦克风");
    } catch (err) {
      showToast(`保存麦克风失败：${err.message}`);
    }
  });
  document.getElementById("btn-dp-refresh-devices")?.addEventListener("click", async () => {
    try {
      const inv = await api("/api/doppler-radar/devices");
      if (appState) appState.doppler_audio_devices = inv;
      renderDopplerRadar(true);
      showToast(inv.has_physical_input ? "已刷新音频设备列表" : "已刷新（当前未检测到物理麦克风）");
    } catch (err) {
      showToast(`刷新设备失败：${err.message}`);
    }
  });

  document.getElementById("btn-dp-sweep")?.addEventListener("click", async () => {
    if (dopplerSweeping) return;
    dopplerSweeping = true;
    renderDopplerRadar(true);
    try {
      const r = await api("/api/doppler-radar/sweep", {
        method: "POST",
        body: JSON.stringify({ apply: true }),
      });
      if (appState && r.state?.config?.doppler_radar) {
        appState.config.doppler_radar = r.state.config.doppler_radar;
      }
      if (appState && r.state?.doppler_radar_state) {
        appState.doppler_radar_state = r.state.doppler_radar_state;
      }
      showToast(r.sweep?.stereo_ready ? "声卡高频自检通过，已自动应用最佳双频载波" : "扫频完成，请查看信噪比提示");
    } catch (err) {
      showToast(`高频自检失败：${err.message}`);
    } finally {
      dopplerSweeping = false;
      renderDopplerRadar(true);
    }
  });

  document.getElementById("btn-dp-toggle")?.addEventListener("click", async () => {
    const activeNow = Boolean(appState?.doppler_radar_state?.active);
    const dryRun = Boolean(document.getElementById("chk-dp-dry-run")?.checked);
    try {
      const r = await api("/api/doppler-radar/control", {
        method: "POST",
        body: JSON.stringify({ active: !activeNow, dry_run: dryRun, max_duration_s: 120 }),
      });
      if (appState) {
        appState.doppler_radar_state = {
          ...(appState.doppler_radar_state || {}),
          active: Boolean(r.active),
          dry_run: Boolean(dryRun),
        };
      }
      renderDopplerRadar(true);
      showToast(r.active ? "双频超声波雷达已启动，请在屏幕前 10–35cm 挥手试试" : "双频超声波雷达已停止");
    } catch (err) {
      showToast(`启动雷达失败：${err.message}`);
    }
  });

  document.getElementById("cv-record-btn")?.addEventListener("click", () => {
    if (recordingTarget?.type === "custom_voice") stopRecording(true);
    else startRecording({ type: "custom_voice" });
  });

  document.getElementById("cv-save-btn")?.addEventListener("click", async () => {
    const mode = document.getElementById("cv-mode").value;
    try {
      await api("/api/preset", {
        method: "POST",
        body: JSON.stringify({
          preset: "custom",
          custom_voice: {
            label: "自定义快捷键",
            short_label: "自定义快捷键",
            mode,
            keys: customDraftKeys,
            tap_stop: mode === "tap",
            tail_ms: Number(document.getElementById("slider-tail").value) || 250,
          },
        }),
      });
      showToast("已保存并启用自定义语音快捷键");
    } catch (err) {
      showToast(`保存失败：${err.message}`);
    }
  });

  document.getElementById("btn-refresh-windows")?.addEventListener("click", async () => {
    try {
      await refreshOpenWindows();
      showToast("已刷新打开的窗口");
    } catch (err) {
      showToast(`刷新失败：${err.message}`);
    }
  });

  document.querySelectorAll("[data-quick-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const rule = JSON.parse(btn.dataset.quickRule || "{}");
        await upsertFocusRule(rule);
        if (windowsLoadedOnce) await refreshOpenWindows().catch(() => {});
      } catch (err) {
        showToast(`添加失败：${err.message}`);
      }
    });
  });

  document.getElementById("focus-rule-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("focus-rule-match");
    const mtype = document.getElementById("focus-rule-type")?.value || "auto";
    const mode = document.getElementById("focus-rule-mode")?.value || "window_only";
    const match = (input?.value || "").trim();
    if (!match) {
      showToast("请输入应用名或窗口标题关键词");
      input?.focus();
      return;
    }
    try {
      await upsertFocusRule({ match, match_type: mtype, mode });
      if (input) input.value = "";
      if (windowsLoadedOnce) await refreshOpenWindows().catch(() => {});
    } catch (err) {
      showToast(`添加失败：${err.message}`);
    }
  });

  document.getElementById("btn-reset-mappings")?.addEventListener("click", async () => {
    const ok = await askConfirm("恢复默认按键", "将清空自定义按键设置并恢复为默认配置，确定继续吗？", "恢复默认");
    if (!ok) return;
    try {
      const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ reset: true }) });
      appState.config.button_mappings = r.button_mappings;
      if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
      renderMappings();
      showToast("已恢复默认按键");
    } catch (err) {
      showToast(`恢复失败：${err.message}`);
    }
  });

  document.getElementById("btn-add-raw-key")?.addEventListener("click", async () => {
    if (!lastRawToken) return;
    try {
      const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ token: lastRawToken, keys: [] }) });
      appState.config.button_mappings = r.button_mappings;
      if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
      if (lastRawToken.startsWith("cc:")) extendedKeysOpen = true;
      renderMappings();
      document.querySelector(`tr[data-token="${esc(lastRawToken)}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" });
      showToast("已添加到按键列表");
    } catch (err) {
      showToast(`添加失败：${err.message}`);
    }
  });

  document.getElementById("btn-install-vbcable")?.addEventListener("click", async () => {
    resetProgress();
    setProgressBusy(true, isMacPlatform() ? "正在安装 BlackHole 2ch…" : "正在安装 VB-CABLE…");
    try {
      await api("/api/setup/vbcable-install", { method: "POST" });
    } catch (err) {
      setProgressBusy(false, "启动安装失败");
      showToast(err.message);
    }
  });

  document.getElementById("btn-import-vbcable")?.addEventListener("click", () => {
    document.getElementById("input-vbcable-file")?.click();
  });

  document.getElementById("input-vbcable-file")?.addEventListener("change", async (e) => {
    const inp = e.currentTarget;
    const file = inp.files && inp.files[0];
    inp.value = "";
    if (!file) return;
    if (file.size > (isMacPlatform() ? 18 : 10) * 1024 * 1024) {
      showToast(isMacPlatform() ? "安装包超过 18 MB 上限" : "安装包超过 10 MB 上限");
      return;
    }
    resetProgress();
    setProgressBusy(true, "正在校验并安装本地安装包…");
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("读取本地文件失败"));
        reader.readAsDataURL(file);
      });
      const commaIdx = dataUrl.indexOf(",");
      const b64 = commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl;
      await api("/api/setup/vbcable-import", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_b64: b64 }),
      });
    } catch (err) {
      setProgressBusy(false, "导入失败");
      showToast(`导入失败：${err.message}`);
    }
  });

  document.getElementById("btn-refresh-dongles")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/setup/dongles", { method: "POST" });
      appState.dongles = r.dongles;
      renderSetup();
      showToast("已刷新蓝牙适配器列表");
    } catch (err) {
      showToast(`刷新失败：${err.message}`);
    }
  });

  document.getElementById("btn-fetch-firmware")?.addEventListener("click", async () => {
    resetProgress();
    setProgressBusy(true, "正在准备适配器启动文件…");
    try {
      await api("/api/setup/firmware-fetch", { method: "POST", body: JSON.stringify({}) });
    } catch (err) {
      setProgressBusy(false, "获取失败");
      showToast(err.message);
    }
  });

  document.getElementById("btn-import-firmware")?.addEventListener("click", () => {
    document.getElementById("input-firmware-file")?.click();
  });

  document.getElementById("input-firmware-file")?.addEventListener("change", async (e) => {
    const inp = e.currentTarget;
    const file = inp.files && inp.files[0];
    inp.value = "";
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      showToast("文件超过 2 MB 上限");
      return;
    }
    try {
      const dataUrl = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("读取本地文件失败"));
        reader.readAsDataURL(file);
      });
      const commaIdx = dataUrl.indexOf(",");
      const b64 = commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl;
      const res = await api("/api/setup/firmware-import", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_b64: b64 }),
      });
      appState.firmware = res.firmware;
      renderSetup();
      showToast(`已导入：${(res.saved || [file.name]).join("、")}`);
    } catch (err) {
      showToast(`导入失败：${err.message}`);
    }
  });

  document.getElementById("btn-restore-bt")?.addEventListener("click", async () => {
    const isMac = isMacPlatform();
    const ok = await askConfirm(
      isMac ? "取消选择适配器" : "恢复原厂蓝牙设置",
      isMac
        ? "将清除当前选择的蓝牙适配器并暂停连接，不会修改系统设置。确定继续吗？"
        : "将把当前蓝牙适配器恢复为系统默认设置，期间遥控器会暂时断开。确定继续吗？",
      isMac ? "取消选择" : "确认恢复"
    );
    if (!ok) return;
    resetProgress();
    setProgressBusy(true, isMac ? "正在取消选择…" : "正在恢复原厂蓝牙设置…");
    try {
      await api("/api/setup/winusb-restore", {
        method: "POST",
        body: JSON.stringify({ instance_id: appState.config.dongle_instance_id }),
      });
    } catch (err) {
      setProgressBusy(false, "恢复失败");
      showToast(err.message);
    }
  });

  document.getElementById("btn-clear-bond")?.addEventListener("click", async () => {
    const ok = await askConfirm(
      "清除配对并重新配对",
      "将删除已保存的配对记录并重新扫描。请同时按住遥控器「主页键 + 菜单键」重新配对。",
      "清除并重配"
    );
    if (!ok) return;
    try {
      await api("/api/actions/clear-bond", { method: "POST" });
      showToast("已清除配对，正在等待遥控器");
    } catch (err) {
      showToast(`操作失败：${err.message}`);
    }
  });

  async function refreshLogs() {
    try {
      const r = await api("/api/logs");
      const lv = document.getElementById("log-viewer");
      lv.textContent = (r.lines || []).join("\n") || "（暂无日志）";
      lv.scrollTop = lv.scrollHeight;
    } catch (err) {
      showToast(`刷新日志失败：${err.message}`);
    }
  }

  document.getElementById("btn-refresh-logs")?.addEventListener("click", refreshLogs);
  document.getElementById("btn-open-datadir")?.addEventListener("click", () => {
    api("/api/actions/open-data-dir", { method: "POST" }).catch(() => {});
  });
  document.getElementById("btn-open-pluginsdir")?.addEventListener("click", () => {
    api("/api/actions/open-plugins-dir", { method: "POST" }).catch(() => {});
  });
  document.getElementById("btn-copy-diagnostics")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/diagnostics");
      const text = r.markdown || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const ta = document.createElement("textarea");
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      showToast("已复制脱敏诊断报告");
    } catch (err) {
      showToast(`生成诊断报告失败：${err.message}`);
    }
  });

  // ── SSE Stream ──
  function connectEvents() {
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (activeEventSource) {
      activeEventSource.close();
      activeEventSource = null;
    }
    const es = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
    activeEventSource = es;
    es.addEventListener("open", () => {
      reconnectDelayMs = 1000;
    });
    es.addEventListener("state", (e) => {
      const partial = JSON.parse(e.data);
      if (appState) {
        Object.assign(appState, partial);
        renderLiveState();
      }
    });
    es.addEventListener("vu", (e) => {
      const { level } = JSON.parse(e.data);
      const safe = Math.max(0, Math.min(1, Number(level || 0)));
      currentVuLevel = safe;
      const pct = Math.min(100, Math.round(safe * 100));
      const vuBar = document.getElementById("vu-bar");
      if (vuBar) vuBar.value = pct;
      const now = performance.now();
      if (now - lastVuTextPaint > 160 || pct === 0) {
        lastVuTextPaint = now;
        const vt = document.getElementById("vu-text");
        if (vt) {
          vt.textContent = pct >= 3 ? `收音 · ${pct}%` : "安静";
          vt.classList.toggle("is-active", pct >= 3);
        }
      }
    });
    es.addEventListener("acoustic_gesture", (e) => {
      try {
        flashAcousticGesture(JSON.parse(e.data));
      } catch {}
    });
    es.addEventListener("acoustic_telemetry", (e) => {
      try {
        const m = JSON.parse(e.data);
        const low = Math.max(0, Math.min(1, Number(m.low_ratio || 0)));
        const high = Math.max(0, Math.min(1, Number(m.high_ratio || 0)));
        const lowEl = document.getElementById("ag-meter-low");
        const highEl = document.getElementById("ag-meter-high");
        if (lowEl) lowEl.value = Math.round(low * 100);
        if (highEl) highEl.value = Math.round(high * 100);
        lastBlowLevel = Math.max(lastBlowLevel, Math.min(1, low * 1.15));
        lastTapLevel = Math.max(lastTapLevel, Math.min(1, high * 1.15));
        const line = document.getElementById("ag-telemetry-line");
        if (line && !Object.keys(agFlashTimers).length) {
          const pendingCnt = Number(m.pending_tap_count || 0);
          if (pendingCnt > 0) {
            line.textContent = `正在感应敲击（已敲 ${pendingCnt} 下）…`;
          } else {
            line.textContent = m.source === "local_mic"
              ? "电脑麦克风实时感应中 · 轻敲桌子 2～4 下或吹气试试"
              : "遥控器实时感应中 · 轻敲外壳 2～4 下或吹气试试";
          }
        }
      } catch {}
    });
    es.addEventListener("doppler_gesture", (e) => {
      try {
        flashDopplerGesture(JSON.parse(e.data));
      } catch {}
    });
    es.addEventListener("doppler_telemetry", (e) => {
      try {
        const m = JSON.parse(e.data);
        lastDpLeftUp = Math.max(lastDpLeftUp, Math.min(1, Number(m.left_up || 0)));
        lastDpLeftDn = Math.max(lastDpLeftDn, Math.min(1, Number(m.left_down || 0)));
        lastDpRightUp = Math.max(lastDpRightUp, Math.min(1, Number(m.right_up || 0)));
        lastDpRightDn = Math.max(lastDpRightDn, Math.min(1, Number(m.right_down || 0)));
        const lSnr = Number(m.left_snr_db ?? 0);
        const rSnr = Number(m.right_snr_db ?? 0);
        const lEl = document.getElementById("dp-snr-left");
        const rEl = document.getElementById("dp-snr-right");
        if (lEl) {
          lEl.textContent = `SNR ${lSnr.toFixed(1)} dB`;
          lEl.classList.toggle("is-good", lSnr >= 16);
        }
        if (rEl) {
          rEl.textContent = `SNR ${rSnr.toFixed(1)} dB`;
          rEl.classList.toggle("is-good", rSnr >= 16);
        }
        const line = document.getElementById("dp-telemetry-line");
        if (line && !Object.keys(dpFlashTimers).length) {
          if (m.calibrating) {
            line.textContent = "正在校准环境底噪基线（请保持 0.5 秒静止）…";
          } else if (m.stereo_ok) {
            line.textContent = "双频载波锁定 · 请在屏幕前 10–35cm 左右挥手或前推后拉";
          } else {
            line.textContent = "超声波载波较弱 · 请适当调高电脑扬声器音量或点击「声卡高频自检」";
          }
        }
      } catch {}
    });
    es.addEventListener("raw_key", (e) => {
      const { token, pressed } = JSON.parse(e.data);
      if (pressed) heldRemoteKeys.add(token);
      else heldRemoteKeys.delete(token);
      const { actual, connected, stage } = remoteContext();
      if (connected && (!actual || stage.id === actual.id)) {
        document.querySelectorAll(`[data-token="${esc(token)}"]`).forEach((el) => {
          el.classList.toggle("is-active", Boolean(pressed));
          if (el.tagName === "TR") el.classList.toggle("is-highlighted", Boolean(pressed));
        });
      }
      if (pressed && token !== "kbd:0x3E") {
        lastRawToken = token;
        const known = token in (appState?.config?.button_mappings || {}) || token in BUTTON_LABELS;
        if (!known) {
          document.getElementById("raw-key-code").textContent = token;
          document.getElementById("raw-key-banner").hidden = false;
        }
      }
    });
    es.addEventListener("setup_progress", async (e) => {
      const msg = JSON.parse(e.data);
      if (msg.message) appendProgress(msg.message);
      if (msg.done) {
        const res = msg.result || {};
        setProgressBusy(false, res.ok ? "操作已完成" : "操作未完成");
        appendProgress(res.ok ? "✓ 已完成" : `✗ 未完成：${res.error || "未知原因"}`);
        showToast(res.ok ? "操作已完成" : `操作未完成：${res.error || "未知原因"}`);
        try {
          appState = await api("/api/state?refresh=1");
          renderLiveState();
        } catch (err) {
          showToast(`刷新状态失败：${err.message}`);
        }
      }
    });
    es.onerror = () => {
      if (activeEventSource === es) {
        es.close();
        activeEventSource = null;
      }
      if (!reconnectTimer) {
        const delay = reconnectDelayMs;
        reconnectDelayMs = delay < 2000 ? 2000 : 5000;
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          connectEvents();
        }, delay);
      }
    };
  }

  async function init() {
    startMeterLoop();
    try {
      appState = await api("/api/state?refresh=1");
      renderLiveState();
      refreshLogs().catch(() => {});
      const wantTab = qs.get("tab");
      if (wantTab && document.getElementById(`tab-${wantTab}`)) {
        selectTab(document.getElementById(`tab-${wantTab}`), false, false);
      } else if (appState.needs_setup) {
        selectTab(document.getElementById("tab-setup"), false, false);
      } else {
        selectTab(document.getElementById("tab-voice"), false, false);
      }
      if (window.location.hash && /^#[a-zA-Z0-9_-]+$/.test(window.location.hash)) {
        const targetEl = document.querySelector(window.location.hash);
        if (targetEl) requestAnimationFrame(() => targetEl.scrollIntoView({ behavior: "instant", block: "start" }));
      }
      connectEvents();
    } catch (err) {
      showToast(`和 Misay 后台的连接断了：${err.message}`);
    }
  }

  init();
})();
