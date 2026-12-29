(() => {
  const qs = new URLSearchParams(window.location.search);
  const TOKEN = qs.get("token") || "";

  // Theme init & toggle (system default unless explicitly overridden)
  const THEME_KEY = "misay.theme";
  function applyTheme(pref) {
    if (pref === "light" || pref === "dark") {
      document.documentElement.setAttribute("data-theme", pref);
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
  }
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved) applyTheme(saved);
  } catch {}

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme");
    const sysDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    const isCurrentlyDark = cur ? cur === "dark" : sysDark;
    const next = isCurrentlyDark ? "light" : "dark";
    applyTheme(next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {}
  });

  const STATUS_TEXT = {
    starting: "正在初始化蓝牙",
    unconfigured: "待完成安装向导",
    scanning: "等待遥控器唤醒",
    connecting: "正在连接遥控器",
    connected: "已连接",
    recording: "正在语音输入",
    always_on: "常开收音中",
    paused: "维护中已暂停",
    error: "适配器异常",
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
    "cc:0x0224": "返回 (CC)",
    "cc:0x0223": "主页 (CC)",
    "cc:0x00E9": "音量+ (CC)",
    "cc:0x00EA": "音量− (CC)",
    "cc:0x00E2": "静音 (CC)",
    "cc:0x00CD": "播放/暂停 (CC)",
  };

  const ACTION_OPTIONS = [
    { label: "— 常用动作 —", keys: null },
    { label: "禁用（无动作）", keys: [] },
    { label: "方向上", keys: ["up"] },
    { label: "方向下", keys: ["down"] },
    { label: "方向左", keys: ["left"] },
    { label: "方向右", keys: ["right"] },
    { label: "上一页 PageUp", keys: ["pageup"] },
    { label: "下一页 PageDown", keys: ["pagedown"] },
    { label: "回车 Enter", keys: ["enter"] },
    { label: "退出 Esc", keys: ["esc"] },
    { label: "退格删除 Backspace", keys: ["backspace"] },
    { label: "右键菜单 Apps", keys: ["apps"] },
    { label: "播放/暂停", keys: ["play_pause"] },
    { label: "下一曲", keys: ["next_track"] },
    { label: "上一曲", keys: ["prev_track"] },
    { label: "音量 +", keys: ["vol_up"] },
    { label: "音量 −", keys: ["vol_down"] },
    { label: "静音", keys: ["vol_mute"] },
    { label: "空格 Space", keys: ["space"] },
    { label: "显示桌面 (Win+D)", keys: ["lwin", "d"] },
    { label: "关闭标签 (Ctrl+W)", keys: ["lctrl", "w"] },
    { label: "切换标签页 · 长按连切 (Ctrl+Tab)", keys: ["lctrl", "tab"] },
    { label: "复制 (Ctrl+C)", keys: ["lctrl", "c"] },
    { label: "粘贴 (Ctrl+V)", keys: ["lctrl", "v"] },
    { label: "撤销 (Ctrl+Z)", keys: ["lctrl", "z"] },
    { label: "切换窗口 · 智能连按 / 长按多选 (Alt+Tab)", keys: ["sticky:lalt+tab"] },
    { label: "窗口列表 · 常驻方向键选 (Ctrl+Alt+Tab)", keys: ["lctrl", "lalt", "tab"] },
    { label: "任务视图 · 全屏选窗口 (Win+Tab)", keys: ["lwin", "tab"] },
    { label: "快速切回上一窗口 / 长按连切 (Alt+Tab)", keys: ["lalt", "tab"] },
    { label: "切换输入框聚焦 / 失焦（评论/刷视频切换）", keys: ["focus:toggle"] },
    { label: "聚焦当前窗口输入框", keys: ["focus:input"] },
    { label: "当前输入框失焦（释放上下键）", keys: ["focus:blur"] },
    { label: "截图 (Win+Shift+S)", keys: ["lwin", "lshift", "s"] },
  ];

  const KEY_DISPLAY = {
    lctrl: "LCtrl",
    rctrl: "RCtrl",
    ctrl: "Ctrl",
    lalt: "LAlt",
    ralt: "RAlt",
    alt: "Alt",
    lopt: "LOpt",
    ropt: "ROpt",
    opt: "Opt",
    lshift: "LShift",
    rshift: "RShift",
    shift: "Shift",
    lwin: "LWin",
    rwin: "RWin",
    win: "Win",
    lcmd: "⌘",
    rcmd: "R⌘",
    cmd: "⌘",
    fn: "Fn",
    up: "↑",
    down: "↓",
    left: "←",
    right: "→",
    enter: "Enter",
    esc: "Esc",
    tab: "Tab",
    space: "Space",
    backspace: "Backspace",
    delete: "Del",
    pageup: "PgUp",
    pagedown: "PgDn",
    home: "Home",
    end: "End",
    equal: "=",
    minus: "−",
    grave: "`",
    apps: "Apps",
    vol_up: "音量+",
    vol_down: "音量−",
    vol_mute: "静音",
    "sticky:lalt+tab": "智能连按 Alt+Tab",
    "sticky:lctrl+tab": "智能连按 Ctrl+Tab",
    "sticky:lcmd+tab": "智能连按 ⌘+Tab",
    "focus:toggle": "聚焦 / 失焦",
    "focus:input": "聚焦输入框",
    "focus:blur": "输入框失焦",
    play_pause: "播放/暂停",
    next_track: "下一曲",
    prev_track: "上一曲",
  };

  const MAC_ACTION_OPTIONS = [
    { label: "— 常用动作 (macOS) —", keys: null },
    { label: "禁用（无动作）", keys: [] },
    { label: "方向上", keys: ["up"] },
    { label: "方向下", keys: ["down"] },
    { label: "方向左", keys: ["left"] },
    { label: "方向右", keys: ["right"] },
    { label: "上一页 PageUp", keys: ["pageup"] },
    { label: "下一页 PageDown", keys: ["pagedown"] },
    { label: "回车 Enter", keys: ["enter"] },
    { label: "退出 Esc", keys: ["esc"] },
    { label: "退格删除 Backspace", keys: ["backspace"] },
    { label: "播放/暂停", keys: ["play_pause"] },
    { label: "下一曲", keys: ["next_track"] },
    { label: "上一曲", keys: ["prev_track"] },
    { label: "音量 +", keys: ["vol_up"] },
    { label: "音量 −", keys: ["vol_down"] },
    { label: "静音", keys: ["vol_mute"] },
    { label: "空格 Space", keys: ["space"] },
    { label: "切换应用 · 智能连按 / 长按多选 (⌘+Tab)", keys: ["sticky:lcmd+tab"] },
    { label: "快速切换应用 (⌘+Tab)", keys: ["lcmd", "tab"] },
    { label: "同应用切窗口 (⌘+`)", keys: ["lcmd", "grave"] },
    { label: "调度中心 (⌃+↑)", keys: ["lctrl", "up"] },
    { label: "关闭标签 (⌘+W)", keys: ["lcmd", "w"] },
    { label: "复制 (⌘+C)", keys: ["lcmd", "c"] },
    { label: "粘贴 (⌘+V)", keys: ["lcmd", "v"] },
    { label: "撤销 (⌘+Z)", keys: ["lcmd", "z"] },
    { label: "截图 (⌘+⇧+4)", keys: ["lcmd", "lshift", "4"] },
    { label: "切换输入框聚焦 / 失焦（评论/刷视频切换）", keys: ["focus:toggle"] },
    { label: "聚焦当前窗口输入框", keys: ["focus:input"] },
    { label: "当前输入框失焦（释放上下键）", keys: ["focus:blur"] },
  ];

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

  let appState = null;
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
  let windowsLoadedOnce = false;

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
    setTimeout(() => {
      if (el.isConnected && !el.contains(document.activeElement)) el.remove();
    }, 4500);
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

  // Tabs
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  function selectTab(tabEl, focusTab = false) {
    for (const t of tabs) {
      const active = t === tabEl;
      t.setAttribute("aria-selected", String(active));
      t.setAttribute("tabindex", active ? "0" : "-1");
      const panel = document.getElementById(t.dataset.panel);
      if (panel) panel.hidden = !active;
    }
    if (focusTab) tabEl.focus();
    if (tabEl?.id === "tab-keys" && !windowsLoadedOnce && appState) {
      windowsLoadedOnce = true;
      refreshOpenWindows().catch(() => {});
    }
  }
  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      if (e.key === "ArrowRight") {
        e.preventDefault();
        selectTab(tabs[(idx + 1) % tabs.length], true);
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        selectTab(tabs[(idx - 1 + tabs.length) % tabs.length], true);
      }
    });
  });

  // Stepper expand/collapse control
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
      const card = document.getElementById(`wizard-card-${n}`);
      if (card) card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  document.querySelectorAll("[data-toggle-step]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const n = Number(btn.dataset.toggleStep);
      const isOpen = document.getElementById(`wizard-card-${n}`)?.getAttribute("data-expanded") === "true";
      if (isOpen) {
        // Collapse softly while keeping stepper clear
        document.getElementById(`wizard-card-${n}`).setAttribute("data-expanded", "false");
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
      s.textContent = "已禁用";
      container.appendChild(s);
      return;
    }
    keys.forEach((k, i) => {
      if (i > 0) {
        const plus = document.createElement("span");
        plus.className = "muted-text";
        plus.textContent = "+";
        container.appendChild(plus);
      }
      const kbd = document.createElement("kbd");
      if (KEY_DISPLAY[k]) {
        kbd.textContent = KEY_DISPLAY[k];
      } else if (k.startsWith("sticky:")) {
        const pretty = k.slice(7).split("+").map((p) => KEY_DISPLAY[p] || p.toUpperCase()).join("+");
        kbd.textContent = `智能连按 ${pretty}`;
      } else {
        kbd.textContent = k.toUpperCase();
      }
      container.appendChild(kbd);
    });
  }

  function renderMicModes() {
    if (!appState || !appState.mic_modes) return;
    const grid = document.getElementById("mic-mode-grid");
    if (!grid) return;
    grid.replaceChildren();
    const cur = appState.config.mic_mode || "hold";
    Object.entries(appState.mic_modes).forEach(([key, meta]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.setAttribute("aria-pressed", String(cur === key));
      const name = document.createElement("span");
      name.className = "preset-name";
      name.textContent = meta.label || key;
      const desc = document.createElement("span");
      desc.className = "preset-desc";
      desc.textContent = meta.desc || "";
      btn.append(name, desc);
      btn.addEventListener("click", async () => {
        try {
          await api("/api/config", { method: "POST", body: JSON.stringify({ mic_mode: key }) });
          showToast(`已切换为：${meta.short_label || meta.label}`);
        } catch (err) {
          showToast(`切换失败：${err.message}`);
        }
      });
      grid.appendChild(btn);
    });
    const tip = document.getElementById("always-on-tip");
    if (tip) tip.hidden = cur !== "always_on";
  }

  function renderPresets() {
    if (!appState || !appState.presets) return;
    const grid = document.getElementById("preset-grid");
    grid.replaceChildren();
    const cur = appState.config.voice_preset;
    Object.entries(appState.presets).forEach(([key, meta]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.setAttribute("aria-pressed", String(cur === key));
      const name = document.createElement("span");
      name.className = "preset-name";
      name.textContent = meta.short_label || meta.label;
      const desc = document.createElement("span");
      desc.className = "preset-desc";
      desc.textContent = meta.mode === "audio_only"
        ? "仅输出音频，不发送快捷键"
        : (meta.mode === "tap" ? "点按切换触发" : (meta.mode === "double_tap" ? "双击切换触发" : "按住持续触发"));
      btn.append(name, desc);
      if (meta.keys?.length) {
        const kg = document.createElement("span");
        kg.className = "kbd-group";
        renderKbdGroup(kg, meta.keys);
        btn.appendChild(kg);
      }
      btn.addEventListener("click", async () => {
        try {
          await api("/api/preset", { method: "POST", body: JSON.stringify({ preset: key }) });
          showToast(`已切换为：${meta.short_label || meta.label}`);
        } catch (err) {
          showToast(`切换失败：${err.message}`);
        }
      });
      grid.appendChild(btn);
    });

    const cBtn = document.createElement("button");
    cBtn.type = "button";
    cBtn.className = "preset-card";
    cBtn.setAttribute("aria-pressed", String(cur === "custom"));
    const cv = appState.config.custom_voice || { mode: "hold", keys: [] };
    const cname = document.createElement("span");
    cname.className = "preset-name";
    cname.textContent = "自定义快捷键";
    const cdesc = document.createElement("span");
    cdesc.className = "preset-desc";
    cdesc.textContent = cv.keys?.length
      ? `${cv.mode === "tap" ? "点按切换" : "按住触发"}`
      : "点击录制任意键盘组合";
    cBtn.append(cname, cdesc);
    if (cv.keys?.length) {
      const ckg = document.createElement("span");
      ckg.className = "kbd-group";
      renderKbdGroup(ckg, cv.keys);
      cBtn.appendChild(ckg);
    }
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

  const REPEAT_BEHAVIOR_KINDS = new Set([
    "hold_repeat",
    "tap_repeat",
    "mod_hold_repeat",
    "sticky",
  ]);

  function renderMappings() {
    if (!appState) return;
    const tbody = document.getElementById("mapping-tbody");
    tbody.replaceChildren();
    const map = appState.config.button_mappings || {};
    const behaviors = appState.button_hold_behaviors || {};
    const orderedKeys = Array.from(
      new Set([...Object.keys(BUTTON_LABELS), ...Object.keys(map)])
    ).filter((k) => k in map || k in BUTTON_LABELS);

    orderedKeys.forEach((token) => {
      const keys = map[token] || [];
      const beh = behaviors[token];
      const tr = document.createElement("tr");
      tr.dataset.token = token;

      const tdName = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = BUTTON_LABELS[token] || "未命名按键";
      const code = document.createElement("div");
      code.className = "mono muted-text";
      code.style.fontSize = "11px";
      code.textContent = token;
      tdName.append(strong, code);

      const tdKeys = document.createElement("td");
      const scell = document.createElement("div");
      scell.className = "shortcut-cell";
      const kgrp = document.createElement("span");
      kgrp.className = "kbd-group";
      renderKbdGroup(kgrp, keys);
      scell.appendChild(kgrp);
      if (beh && beh.kind && beh.kind !== "none" && beh.badge) {
        const badge = document.createElement("span");
        const isRepeat = REPEAT_BEHAVIOR_KINDS.has(beh.kind);
        badge.className = `hold-badge ${isRepeat ? "hold-badge-repeat" : "hold-badge-once"}`;
        badge.textContent = beh.badge;
        if (beh.detail) badge.title = beh.detail;
        scell.appendChild(badge);
      }
      tdKeys.appendChild(scell);

      const tdSel = document.createElement("td");
      const sel = document.createElement("select");
      sel.className = "select-input";
      sel.setAttribute("aria-label", `${BUTTON_LABELS[token] || token} 常用动作`);
      const options = getActionOptions();
      options.forEach((opt, i) => {
        const o = document.createElement("option");
        o.value = String(i);
        o.textContent = opt.label;
        if (
          Array.isArray(opt.keys) &&
          opt.keys.length === keys.length &&
          opt.keys.every((k, idx) => k === keys[idx])
        ) {
          o.selected = true;
        }
        sel.appendChild(o);
      });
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
          showToast(`已更新 ${BUTTON_LABELS[token] || token}`);
        } catch (err) {
          showToast(`保存失败：${err.message}`);
        }
      });
      tdSel.appendChild(sel);

      const tdRec = document.createElement("td");
      const recBtn = document.createElement("button");
      recBtn.type = "button";
      const isRec = recordingTarget && recordingTarget.type === "mapping" && recordingTarget.token === token;
      recBtn.className = isRec ? "btn btn-recording btn-sm" : "btn btn-secondary btn-sm";
      recBtn.textContent = isRec ? "按键中… (松手保存)" : "录制按键";
      recBtn.addEventListener("click", () => {
        if (isRec) stopRecording(true);
        else startRecording({ type: "mapping", token });
      });
      tdRec.appendChild(recBtn);

      tr.append(tdName, tdKeys, tdSel, tdRec);
      tbody.appendChild(tr);
    });
  }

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
      if (s1Sub) s1Sub.textContent = "将遥控器语音变成 macOS 通用麦克风输入，自动保护 Mac mini 扬声器";
      if (flowOut) flowOut.textContent = "BlackHole 2ch";
      if (trustRow) {
        trustRow.replaceChildren(
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "Apple 官方公证签名" }),
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "SHA-256 校验" }),
          Object.assign(document.createElement("span"), { className: "trust-chip", textContent: "自动保护默认外放音箱" })
        );
      }
      if (impSum) impSum.textContent = "下载慢或离线环境？手动导入 BlackHole .pkg / .zip";
      if (impDesc) impDesc.textContent = "点击一键安装会自动下载并校验 BlackHole 2ch 官方安装包（Apple 公证 + SHA-256 校验），需一次管理员密码完成驱动安装。也可以手动导入本地 .pkg 或包含 .pkg 的 .zip（上限 18 MB）。";
      if (impBtn) impBtn.textContent = "手动导入 BlackHole PKG/ZIP";
      if (impInput) impInput.accept = ".pkg,.zip";
      if (s2Title) s2Title.textContent = "选择蓝牙适配器（USB 蓝牙棒免驱直通 / 内置蓝牙）";
      if (s2Sub) s2Sub.textContent = "macOS 外置 USB 蓝牙棒通过 libusb 免驱直通，不影响本机蓝牙键鼠耳机；已屏蔽网卡与存储设备";
      if (restoreBtn) restoreBtn.textContent = "取消选择适配器";
      if (pluginsDesc) {
        pluginsDesc.textContent = "如果换了其他蓝牙棒或遥控器，复制脱敏硬件报告（已内置远端仓库直链与离线接口速查），把 AI 生成的 .py 插件放进 ~/Library/Application Support/Misay/plugins/ 重启即生效。";
      }
      const compDesc = document.querySelector("#setup-complete-card p");
      if (compDesc) {
        compDesc.textContent = "虚拟麦克风（BlackHole 2ch）、蓝牙适配器与遥控器配对都已配置完成，现在可以随时按语音键说话。";
      }
      const quickRow = document.querySelector(".quick-rule-row");
      if (quickRow && quickRow.dataset.platform !== "darwin") {
        quickRow.dataset.platform = "darwin";
        quickRow.replaceChildren(Object.assign(document.createElement("span"), { className: "muted-text", textContent: "一键添加：" }));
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
          b.className = "btn btn-secondary btn-sm";
          b.textContent = `${rule.label} · ${rule.mode === "auto_input" ? "自动聚焦" : "仅激活窗口"}`;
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
    const form = env.form_factor === "laptop" ? (isMac ? "MacBook" : "笔记本电脑") : (isMac ? (env.model_name || "Mac mini / 桌面") : "台式机");
    const osText = env.os_build ? `${env.os_name} (${env.os_build})` : (env.os_name || (isMac ? "macOS" : "Windows"));
    osEl.textContent = `${osText} · ${form}`;

    chipsEl.replaceChildren();
    chipsEl.appendChild(makeChip(env.is_admin ? "管理员权限" : "非管理员（可能受限）", env.is_admin ? "env-chip-ok" : "env-chip-warn"));
    chipsEl.appendChild(makeChip(vb.speaker_protected ? "外放已保护" : "外放待检查", vb.speaker_protected ? "env-chip-ok" : "env-chip-warn"));
    if (isMac) {
      chipsEl.appendChild(makeChip(env.accessibility_trusted ? "辅助功能已授权" : "辅助功能未授权", env.accessibility_trusted ? "env-chip-ok" : "env-chip-warn"));
      if (env.webview2_installed) {
        chipsEl.appendChild(makeChip("原生 WKWebView", "env-chip-ok"));
      }
    } else {
      chipsEl.appendChild(makeChip(env.mic_privacy_ok !== false ? "麦克风权限正常" : "麦克风权限已关闭", env.mic_privacy_ok !== false ? "env-chip-ok" : "env-chip-warn"));
      if (env.webview2_installed) {
        chipsEl.appendChild(makeChip("原生 WebView2", "env-chip-ok"));
      }
    }

    if (micAlert) {
      micAlert.hidden = env.mic_privacy_ok !== false;
    }
    if (axAlert) {
      axAlert.hidden = !(isMac && env.accessibility_trusted === false);
    }
  }

  function updateStepperVisual(step1Done, step2Done, step3Done, bleStatus) {
    const states = [
      { n: 1, done: step1Done, sub: step1Done ? "已就绪" : "待安装驱动" },
      { n: 2, done: step2Done, sub: step2Done ? "已接管" : "待选择蓝牙" },
      {
        n: 3,
        done: step3Done,
        sub: step3Done
          ? "已连接"
          : (bleStatus === "error"
            ? (isMacPlatform() ? "需切换蓝牙棒" : "连接受阻")
            : (appState?.bond_exists ? "待按键唤醒" : (bleStatus === "scanning" ? "扫描中…" : "待配对"))),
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

    const allDone = step1Done && step2Done && step3Done;
    const compCard = document.getElementById("setup-complete-card");
    if (compCard) compCard.hidden = !allDone;

    // Auto-advance when a step flips from incomplete -> complete, or on initial load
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
    const step2Done = Boolean(hasWinusb);
    const step3Done = Boolean(ble.status === "connected" || ble.status === "recording" || ble.status === "always_on");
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
    const driverLabel = isMac ? "BlackHole 2ch" : "VB-CABLE";
    // Step 1: VB-CABLE / BlackHole 2ch
    const vbBadge = document.getElementById("wiz-vb-badge");
    vbBadge.className = step1Done ? "badge badge-ok" : "badge badge-pending";
    vbBadge.textContent = step1Done ? "已就绪" : "待安装";

    const vbBtn = document.getElementById("btn-install-vbcable");
    if (vbBtn) {
      vbBtn.textContent = step1Done
        ? "重新检查 / 修复虚拟麦"
        : (isMac ? (vb.cached_pkg ? "安装已缓存 BlackHole 2ch" : "一键安装 BlackHole 2ch") : (vb.bundled_zip ? "一键安装内置 VB-CABLE" : "一键加速安装 VB-CABLE"));
      vbBtn.className = step1Done ? "btn btn-secondary" : "btn btn-primary";
    }

    const vbGrid = document.getElementById("wiz-vb-details");
    vbGrid.replaceChildren();
    const tiles = [
      { label: "默认播放外放（应保持音箱）", val: `${vb.default_render?.name || "未检测"}${vb.speaker_protected ? "" : (isMac ? "（⚠ 勿设为 BlackHole）" : "（⚠ 勿设为 CABLE）")}` },
      { label: "默认录音麦克风", val: `${vb.default_capture?.name || "未检测"}${vb.is_default_mic ? " · 已生效" : ""}` },
      { label: "Misay 实时音频引擎", val: appState.audio_ready ? `已就绪 · ${appState.audio_device}` : (step1Done ? "等待刷新" : "安装完成后自动启用") },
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

    // Step 2: Dongles & environment-aware guidance
    const btBadge = document.getElementById("wiz-bt-badge");
    btBadge.className = step2Done ? "badge badge-ok" : "badge badge-pending";
    btBadge.textContent = step2Done ? "已接管" : "待接管";

    const btBanner = document.getElementById("bt-env-banner");
    if (btBanner) {
      const hasRecommendedUsb = dongles.some((d) => d.support_tier === "recommended" && !d.is_builtin_likely);
      const onlyBuiltin = dongles.length > 0 && dongles.every((d) => d.is_builtin_likely);
      const pairedCnt = Number(env.paired_bt_devices_count || 0);
      if (hasRecommendedUsb) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-info";
        btBanner.textContent = isMac
          ? "已检测到推荐的独立 Realtek USB 蓝牙棒，macOS 下直接通过 libusb 免驱通信，不影响本机蓝牙与网络。"
          : "已检测到推荐的独立 Realtek USB 蓝牙棒，接管后不会影响 Wi-Fi 或有线网络。";
      } else if (onlyBuiltin && !step2Done) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-warn";
        btBanner.textContent = isMac
          ? "当前未检测到外置 USB 蓝牙棒。由于 macOS 系统内置蓝牙（与 Windows 一样）硬性拦截了小米 4S 遥控器的 0x1812 私有语音通道，请将独立 USB 蓝牙棒（如绿联 RTL8851BU / TP-Link UB500 RTL8761BU）插入 Mac mini USB 口（纯 Type-C 接口的 Mac mini M4 / MacBook 可通过 USB-C 转接头或扩展坞接入）——macOS 下无需装任何驱动，插上即自动识别直连，且不影响原有的蓝牙键盘、鼠标或耳机。"
          : `当前仅检测到电脑内置蓝牙${env.form_factor === "laptop" ? "（笔记本）" : ""}${pairedCnt > 0 ? `，且系统当前有 ${pairedCnt} 个已连接/已配对蓝牙设备` : ""}。接管会停用 Windows 原生蓝牙（蓝牙耳机/键鼠会断开，Wi-Fi 不受影响）；若平时仍需使用其他蓝牙外设，建议另插一个 ¥15–39 的 Realtek USB 蓝牙棒。`;
      } else if (!dongles.length) {
        btBanner.hidden = false;
        btBanner.className = "callout callout-warn";
        btBanner.textContent = "未检测到可用的 USB 总线蓝牙适配器。请插入独立 Realtek USB 蓝牙棒（推荐 RTL8851BU / RTL8761BU）后点击「刷新蓝牙设备」。";
      } else {
        btBanner.hidden = true;
      }
    }

    const nonUsbBox = document.getElementById("non-usb-bt-box");
    const nonUsbList = env.non_usb_bluetooth || [];
    if (nonUsbBox) {
      if (nonUsbList.length) {
        nonUsbBox.hidden = false;
        nonUsbBox.textContent = `另检测到 ${nonUsbList.length} 个非 USB 总线内置蓝牙（${nonUsbList.map((x) => x.name).join("、")}），WinUSB 无法直接接管此类 UART/SDIO 接口，请使用外置 USB 蓝牙棒。`;
      } else {
        nonUsbBox.hidden = true;
      }
    }

    const dList = document.getElementById("dongle-list");
    dList.replaceChildren();
    if (!dongles.length) {
      const empty = document.createElement("div");
      empty.className = "muted-text";
      empty.textContent = "暂无可接管的 USB 蓝牙适配器。";
      dList.appendChild(empty);
    } else {
      dongles.forEach((d) => {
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
        strong.textContent = d.name;
        nameRow.appendChild(strong);

        const tierBadge = document.createElement("span");
        if (d.support_tier === "recommended") {
          tierBadge.className = "badge badge-accent";
          tierBadge.textContent = "T1 推荐";
        } else if (d.support_tier === "caution") {
          tierBadge.className = "badge badge-pending";
          tierBadge.textContent = d.is_builtin_likely ? "电脑内置 · 慎用" : "需注意";
        } else if (d.support_tier === "not_recommended") {
          tierBadge.className = "badge badge-danger";
          tierBadge.textContent = "不推荐";
        } else {
          tierBadge.className = "badge badge-neutral";
          tierBadge.textContent = "通用兼容";
        }
        nameRow.appendChild(tierBadge);

        if (d.is_builtin_likely) {
          const bTag = document.createElement("span");
          bTag.className = "badge badge-neutral";
          bTag.textContent = "内置接口";
          nameRow.appendChild(bTag);
        } else if (d.removable === true) {
          const uTag = document.createElement("span");
          uTag.className = "badge badge-neutral";
          uTag.textContent = "独立 USB";
          nameRow.appendChild(uTag);
        }

        const sub = document.createElement("div");
        sub.className = "dongle-sub";
        const drvTxt = isMac
          ? (isInUseOk ? (d.moniker === "corebluetooth:builtin" ? "CoreBluetooth 已启用" : "libusb 免驱直通就绪") : "可点击启用")
          : (d.is_winusb
            ? (
                isInUseOk
                  ? (d.open_rw_ok ? "WinUSB 已接管且可用" : "WinUSB 运行中（已独占）")
                  : (isConfiguredTarget ? "WinUSB 需重启接口" : "当前被其他程序绑定为 WinUSB（未由 Misay 接管）")
              )
            : `当前为原厂蓝牙驱动 (${d.service || d.inf || "未接管"})`);
        sub.textContent = `${d.chip_hint || "USB 蓝牙"} · ${drvTxt}`;

        info.append(nameRow, sub);

        const act = document.createElement("button");
        act.type = "button";
        act.className = isInUseOk
          ? "btn btn-secondary btn-sm"
          : ((d.support_tier === "recommended" && (isMac || !d.is_winusb)) ? "btn btn-primary btn-sm" : "btn btn-secondary btn-sm");
        act.textContent = isMac
          ? (isInUseOk ? "已启用" : "启用此适配器")
          : (isInUseOk ? "已接管" : (d.is_winusb ? "重新接管" : "接管此蓝牙棒"));
        act.disabled = isInUseOk || d.is_disabled;
        act.addEventListener("click", async () => {
          const ok = isMac
            ? await askConfirm(
              "确认启用蓝牙适配器",
              `将使用「${d.name}」连接小米遥控器（macOS 无需替换系统驱动，不会影响 Wi-Fi 或现有蓝牙外设）。`,
              "确认启用"
            )
            : await askConfirm(
              "确认接管蓝牙适配器",
              `将把「${d.name}」切换到官方 WinUSB 驱动供小米遥控器独占使用${
                d.is_builtin_likely
                  ? `\n\n⚠ 这是电脑内置蓝牙，接管后 Windows 系统蓝牙会被停用${Number(env.paired_bt_devices_count || 0) > 0 ? `，当前 ${Number(env.paired_bt_devices_count || 0)} 个已配对蓝牙设备会断开` : ""}（Wi-Fi 不受影响）。`
                  : "（不影响 Wi-Fi 和有线网卡，可随时一键恢复原厂驱动）。"
              }`,
              "确认接管"
            );
          if (!ok) return;
          resetProgress();
          setProgressBusy(true, isMac ? "正在启用蓝牙适配器…" : "正在接管蓝牙适配器…");
          try {
            await api("/api/setup/winusb-takeover", {
              method: "POST",
              body: JSON.stringify({ instance_id: d.instance_id }),
            });
          } catch (err) {
            setProgressBusy(false, "接管失败");
            showToast(`操作失败：${err.message}`);
          }
        });

        top.append(info, act);
        item.appendChild(top);

        if (d.caution_reason && !isInUseOk) {
          const cBox = document.createElement("div");
          cBox.className = "dongle-caution";
          cBox.textContent = d.caution_reason;
          item.appendChild(cBox);
        }

        const tech = document.createElement("details");
        tech.className = "dongle-tech";
        const sum = document.createElement("summary");
        sum.textContent = "查看硬件 ID 与驱动详情";
        const tb = document.createElement("div");
        tb.className = "dongle-tech-body mono";
        tb.textContent = `VID:PID=${(d.vid || "—").toUpperCase()}:${(d.pid || "—").toUpperCase()} · ${d.instance_id} · INF=${d.inf || "—"} · SVC=${d.service || "—"}`;
        tech.append(sum, tb);
        item.appendChild(tech);

        dList.appendChild(item);
      });
    }

    const fwEl = document.getElementById("wiz-fw-details");
    if (fwEl) {
      const fw = appState.firmware || {};
      const files = fw.files || [];
      if (files.length) {
        const summary = files.slice(0, 4).map((f) => `${f.name} (${Math.max(1, Math.round((f.size || 0) / 1024))} KB)`).join("、");
        fwEl.textContent = `已缓存冷启动固件：${summary}${files.length > 4 ? ` 等 ${files.length} 个文件` : ""}`;
      } else {
        fwEl.textContent = "尚未缓存冷启动固件（接管时自动从本机驱动库提取，缺失时自动从 linux-firmware 获取）。";
      }
    }

    // Step 3: Pairing
    const pairBadge = document.getElementById("wiz-pair-badge");
    pairBadge.className = step3Done ? "badge badge-ok" : (ble.status === "scanning" ? "badge badge-accent" : "badge badge-pending");
    pairBadge.textContent = step3Done ? "已连接" : (appState.bond_exists ? "已配对（待唤醒）" : (ble.status === "scanning" ? "正在扫描…" : "未配对"));
    document.getElementById("wiz-pair-details").textContent =
      `目标遥控器：${appState.config.target_address || "自动扫描发现"} · 配对密钥：${appState.bond_exists ? "已保存" : "无"} · 状态：${STATUS_TEXT[ble.status] || ble.status}${ble.status === "error" && ble.last_error ? ` · ${ble.last_error}` : ""}`;

    const repoLink = document.getElementById("link-github-repo");
    if (repoLink && appState.repo_url) repoLink.href = appState.repo_url;

    const plgEl = document.getElementById("plugins-summary");
    if (plgEl && appState.plugins) {
      const fw = (appState.plugins.firmware || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const rm = (appState.plugins.remotes || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const errs = appState.plugins.errors || [];
      plgEl.textContent = `固件插件：${fw || "无"} ｜ 遥控器插件：${rm || "无"}${errs.length ? ` ｜ ⚠ 加载失败 ${errs.length} 个` : ""}`;
    }
  }

  const FOCUS_MODE_LABELS = {
    auto_input: "自动聚焦输入框",
    window_only: "仅激活窗口",
    off: "不干预",
  };
  const FOCUS_MATCH_TYPE_LABELS = {
    auto: "智能匹配",
    process: "进程名",
    title: "窗口标题",
  };
  const FOCUS_SOURCE_LABELS = {
    user_rule: "自定义",
    builtin_media: "内置媒体默认",
    default: "全局默认",
  };

  async function saveFocusRules(rules, msg = "已保存窗口聚焦规则") {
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
    if (idx >= 0) {
      cur[idx] = { ...cur[idx], ...rule };
    } else {
      cur.unshift(rule);
    }
    await saveFocusRules(cur, `已设置「${rule.label || rule.match}」→ ${FOCUS_MODE_LABELS[rule.mode] || rule.mode}`);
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
      const td = document.createElement("td");
      td.colSpan = 4;
      td.className = "muted-text";
      td.textContent = "暂无自定义规则（当前仅使用内置媒体默认与全局开关）。";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rules.forEach((rule, idx) => {
      const tr = document.createElement("tr");

      const tdMatch = document.createElement("td");
      const strong = document.createElement("strong");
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
      del.className = "btn btn-danger-outline btn-sm";
      del.textContent = "删除";
      del.addEventListener("click", async () => {
        const next = rules.filter((_, i) => i !== idx);
        try {
          await saveFocusRules(next, `已删除「${rule.label || rule.match}」规则`);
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
      box.hidden = false;
      const empty = document.createElement("div");
      empty.className = "muted-text";
      empty.textContent = "未获取到其他可见窗口。";
      box.appendChild(empty);
      return;
    }
    box.hidden = false;
    wins.forEach((w) => {
      const row = document.createElement("div");
      row.className = "open-window-item";

      const info = document.createElement("div");
      info.className = "open-window-info";
      const t = document.createElement("strong");
      t.textContent = w.title || w.process || "未命名窗口";
      const sub = document.createElement("span");
      sub.className = "muted-text mono";
      sub.textContent = `${w.process || "未知进程"}${w.minimized ? " · 已最小化" : ""}`;
      info.append(t, sub);

      const badge = document.createElement("span");
      badge.className = `badge ${w.mode === "auto_input" ? "badge-accent" : (w.mode === "off" ? "badge-neutral" : "badge-pending")}`;
      badge.textContent = `${FOCUS_MODE_LABELS[w.mode] || w.mode} · ${FOCUS_SOURCE_LABELS[w.source] || w.source}`;

      const sel = document.createElement("select");
      sel.className = "select-input open-window-select";
      sel.setAttribute("aria-label", `为 ${w.process || w.title} 设置聚焦规则`);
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
            match: useProc ? w.process : w.title.slice(0, 40),
            match_type: useProc ? "process" : "title",
            mode,
            label: (w.title || w.process || "").slice(0, 24),
          });
          await refreshOpenWindows();
        } catch (err) {
          showToast(`添加规则失败：${err.message}`);
        }
      });

      row.append(info, badge, sel);
      box.appendChild(row);
    });
  }

  function renderLiveState() {
    if (!appState) return;
    const vChip = document.getElementById("version-chip");
    if (vChip && appState.version) vChip.textContent = `v${appState.version}`;

    const ble = appState.ble || {};
    const pill = document.getElementById("conn-pill");
    const status = ble.status || "unconfigured";
    pill.className = `status-pill status-${status}`;
    document.getElementById("conn-text").textContent = STATUS_TEXT[status] || status;
    pill.title = ble.last_error || "";

    const bat = document.getElementById("battery-pill");
    if (ble.battery_pct !== null && ble.battery_pct !== undefined) {
      bat.hidden = false;
      bat.textContent = `电量 ${ble.battery_pct}%`;
    } else {
      bat.hidden = true;
    }

    const { needsSetup } = computeSetupState();
    appState.needs_setup = needsSetup;
    const setupDot = document.getElementById("tab-setup-dot");
    if (setupDot) setupDot.hidden = !needsSetup;
    const reminder = document.getElementById("setup-reminder-banner");
    if (reminder) reminder.hidden = !needsSetup;

    const bleErrBanner = document.getElementById("ble-error-banner");
    const bleErrText = document.getElementById("ble-error-text");
    const pairErrBanner = document.getElementById("wiz-pair-error-banner");
    const pairErrText = document.getElementById("wiz-pair-error-text");
    const showBleErr = status === "error" && Boolean(ble.last_error);
    if (bleErrBanner) bleErrBanner.hidden = !showBleErr;
    if (bleErrText) bleErrText.textContent = showBleErr ? ble.last_error : "";
    if (pairErrBanner) pairErrBanner.hidden = !showBleErr;
    if (pairErrText) pairErrText.textContent = showBleErr ? ble.last_error : "";

    document.getElementById("stat-frames").textContent = String(ble.frames_total || 0);
    document.getElementById("stat-drops").textContent = String(ble.drops_total || 0);
    document.getElementById("stat-preset").textContent = appState.active_preset?.short_label || appState.active_preset?.label || "—";
    document.getElementById("audio-dev-label").textContent = appState.audio_ready
      ? appState.audio_device
      : "尚未就绪（请在安装向导完成第 1 步）";
    const audioPill = document.getElementById("audio-ready-pill");
    if (audioPill) {
      audioPill.className = appState.audio_ready ? "badge badge-ok" : "badge badge-pending";
      audioPill.textContent = appState.audio_ready ? "引擎就绪" : "待安装";
    }

    const gain = Number(appState.config.audio_gain ?? 1.2);
    document.getElementById("slider-gain").value = String(gain);
    document.getElementById("gain-value").textContent = `${gain.toFixed(1)}x`;

    const tail = appState.config.voice_tail_ms ?? appState.active_preset?.tail_ms ?? 250;
    document.getElementById("slider-tail").value = String(tail);
    document.getElementById("tail-value").textContent = `${tail} ms`;

    document.getElementById("chk-keymap").checked = Boolean(appState.config.enable_key_mapping);
    const chkAutoFocus = document.getElementById("chk-auto-focus");
    if (chkAutoFocus) {
      chkAutoFocus.checked = appState.config.auto_focus_after_switch !== false;
    }
    document.getElementById("chk-autostart").checked = Boolean(appState.autostart);

    renderMicModes();
    renderPresets();
    if (!recordingTarget) renderMappings();
    renderFocusRules();
    renderSetup();
  }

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

  // Shortcut recording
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
      btn.textContent = "录制快捷键";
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
          showToast(`已录制：${recordedCombo.map((k) => KEY_DISPLAY[k] || k).join("+")}`);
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
    e.preventDefault();
    e.stopPropagation();
    if (e.code === "Escape" && recordedCombo.length === 0) {
      stopRecording(false);
      return;
    }
    const key = codeToMisayKey(e.code);
    if (!key) return;
    if (!recordedCombo.includes(key)) {
      recordedCombo.push(key);
    }
    if (recordingTarget.type === "custom_voice") {
      renderKbdGroup(document.getElementById("cv-keys-preview"), recordedCombo);
    }
  }, true);

  window.addEventListener("keyup", (e) => {
    if (!recordingTarget) return;
    e.preventDefault();
    e.stopPropagation();
    if (recordedCombo.length > 0) {
      stopRecording(true);
    }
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

  // Remote visual click -> scroll row
  document.querySelectorAll("[data-token]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tok = btn.dataset.token;
      const row = document.querySelector(`tr[data-token="${esc(tok)}"]`);
      if (row) {
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        row.classList.add("is-highlighted");
        setTimeout(() => row.classList.remove("is-highlighted"), 1200);
      }
    });
  });

  // Wire controls
  document.getElementById("btn-reconnect").addEventListener("click", async () => {
    try {
      await api("/api/actions/reconnect", { method: "POST" });
      showToast("已发起重新连接");
    } catch (e) {
      showToast(`重连失败：${e.message}`);
    }
  });
  document.getElementById("btn-ble-error-retry")?.addEventListener("click", () => {
    document.getElementById("btn-reconnect").click();
  });
  document.getElementById("btn-pair-reconnect").addEventListener("click", async () => {
    try {
      await api("/api/actions/reconnect", { method: "POST" });
      showToast("已开始扫描 / 重连遥控器");
    } catch (e) {
      showToast(`重连失败：${e.message}`);
    }
  });
  document.getElementById("btn-test-tone").addEventListener("click", async () => {
    try {
      await api("/api/actions/test-tone", { method: "POST" });
      showToast("已向虚拟麦克风播放 1 秒 440Hz 测试音");
    } catch (e) {
      showToast(e.message);
    }
  });
  document.getElementById("btn-wiz-test-mic").addEventListener("click", () => {
    document.getElementById("btn-test-tone").click();
  });
  document.getElementById("btn-wiz1-test-mic").addEventListener("click", () => {
    document.getElementById("btn-test-tone").click();
  });
  document.getElementById("btn-set-default-mic").addEventListener("click", async () => {
    try {
      const r = await api("/api/actions/set-default-mic", { method: "POST" });
      appState.vbcable = r.vbcable;
      renderSetup();
      showToast(isMacPlatform() ? "已将 BlackHole 2ch 设为默认麦克风" : "已将 CABLE Output 设为默认麦克风");
    } catch (e) {
      showToast(e.message);
    }
  });
  document.getElementById("btn-wiz-set-mic").addEventListener("click", () => {
    document.getElementById("btn-set-default-mic").click();
  });

  document.getElementById("btn-open-mic-privacy")?.addEventListener("click", async () => {
    try {
      await api("/api/actions/open-mic-privacy", { method: "POST" });
      showToast(isMacPlatform() ? "已打开 macOS 麦克风隐私设置" : "已打开 Windows 麦克风隐私设置");
    } catch (e) {
      showToast(`打开设置失败：${e.message}`);
    }
  });

  document.getElementById("btn-open-accessibility")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/actions/open-accessibility", { method: "POST" });
      showToast(r.accessibility_trusted ? "辅助功能权限已就绪" : "请在系统设置中勾选 Misay / 终端");
    } catch (e) {
      showToast(`打开辅助功能设置失败：${e.message}`);
    }
  });

  document.getElementById("slider-gain").addEventListener("input", (e) => {
    document.getElementById("gain-value").textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-gain").addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ audio_gain: Number(e.target.value) }) });
    } catch (err) {
      showToast(`保存增益失败：${err.message}`);
    }
  });

  document.getElementById("slider-tail").addEventListener("input", (e) => {
    document.getElementById("tail-value").textContent = `${e.target.value} ms`;
  });
  document.getElementById("slider-tail").addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ voice_tail_ms: Number(e.target.value) }) });
    } catch (err) {
      showToast(`保存尾音缓冲失败：${err.message}`);
    }
  });

  document.getElementById("chk-keymap").addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ enable_key_mapping: e.target.checked }) });
      showToast(e.target.checked ? "已启用按键映射" : "已暂停按键映射");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`切换按键映射失败：${err.message}`);
    }
  });

  document.getElementById("chk-auto-focus")?.addEventListener("change", async (e) => {
    try {
      await api("/api/config", { method: "POST", body: JSON.stringify({ auto_focus_after_switch: e.target.checked }) });
      showToast(e.target.checked ? "已开启切换窗口后自动聚焦输入框" : "已关闭切换后自动聚焦输入框");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`切换自动聚焦设置失败：${err.message}`);
    }
  });

  document.getElementById("chk-autostart").addEventListener("change", async (e) => {
    try {
      const r = await api("/api/actions/autostart", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) });
      e.target.checked = r.autostart;
      showToast(r.autostart ? "已开启开机自启" : "已关闭开机自启");
    } catch (err) {
      e.target.checked = !e.target.checked;
      showToast(`设置自启失败：${err.message}`);
    }
  });

  document.getElementById("cv-record-btn").addEventListener("click", () => {
    if (recordingTarget?.type === "custom_voice") stopRecording(true);
    else startRecording({ type: "custom_voice" });
  });

  document.getElementById("cv-save-btn").addEventListener("click", async () => {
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
      showToast(`保存自定义快捷键失败：${err.message}`);
    }
  });

  document.getElementById("btn-refresh-windows")?.addEventListener("click", async () => {
    try {
      await refreshOpenWindows();
      showToast("已刷新当前打开的窗口列表");
    } catch (err) {
      showToast(`刷新窗口失败：${err.message}`);
    }
  });

  document.querySelectorAll("[data-quick-rule]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const rule = JSON.parse(btn.dataset.quickRule || "{}");
        await upsertFocusRule(rule);
        if (windowsLoadedOnce) await refreshOpenWindows().catch(() => {});
      } catch (err) {
        showToast(`添加规则失败：${err.message}`);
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
      showToast("请输入进程名或窗口标题关键词");
      input?.focus();
      return;
    }
    try {
      await upsertFocusRule({ match, match_type: mtype, mode });
      if (input) input.value = "";
      if (windowsLoadedOnce) await refreshOpenWindows().catch(() => {});
    } catch (err) {
      showToast(`添加规则失败：${err.message}`);
    }
  });

  document.getElementById("btn-reset-mappings").addEventListener("click", async () => {
    const ok = await askConfirm("恢复默认按键映射", "将清空所有自定义按键设置并恢复为默认配置，是否继续？", "恢复默认");
    if (!ok) return;
    try {
      const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ reset: true }) });
      appState.config.button_mappings = r.button_mappings;
      if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
      renderMappings();
      showToast("已恢复默认按键映射");
    } catch (err) {
      showToast(`恢复默认映射失败：${err.message}`);
    }
  });

  document.getElementById("btn-add-raw-key").addEventListener("click", async () => {
    if (!lastRawToken) return;
    try {
      const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ token: lastRawToken, keys: [] }) });
      appState.config.button_mappings = r.button_mappings;
      if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
      renderMappings();
      const row = document.querySelector(`tr[data-token="${esc(lastRawToken)}"]`);
      if (row) row.scrollIntoView({ behavior: "smooth", block: "center" });
      showToast(`已添加 ${lastRawToken} 到映射列表`);
    } catch (err) {
      showToast(`添加按键失败：${err.message}`);
    }
  });

  document.getElementById("btn-install-vbcable").addEventListener("click", async () => {
    resetProgress();
    setProgressBusy(true, isMacPlatform() ? "正在下载并安装 BlackHole 2ch…" : "正在下载并安装 VB-CABLE…");
    try {
      await api("/api/setup/vbcable-install", { method: "POST" });
    } catch (e) {
      setProgressBusy(false, "启动安装失败");
      showToast(e.message);
    }
  });

  document.getElementById("btn-import-vbcable").addEventListener("click", () => {
    document.getElementById("input-vbcable-file")?.click();
  });

  document.getElementById("input-vbcable-file").addEventListener("change", async (e) => {
    const inp = e.currentTarget;
    const file = inp.files && inp.files[0];
    inp.value = "";
    if (!file) return;
    if (file.size > (isMacPlatform() ? 18 : 10) * 1024 * 1024) {
      showToast(isMacPlatform() ? "安装包超过 18 MB 上限" : "ZIP 安装包超过 10 MB 上限");
      return;
    }
    resetProgress();
    setProgressBusy(true, isMacPlatform() ? "正在校验并安装本地 BlackHole 安装包…" : "正在校验并安装本地 VB-CABLE ZIP…");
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

  document.getElementById("btn-refresh-dongles").addEventListener("click", async () => {
    try {
      const r = await api("/api/setup/dongles", { method: "POST" });
      appState.dongles = r.dongles;
      renderSetup();
      showToast("已刷新 USB 蓝牙设备列表");
    } catch (err) {
      showToast(`刷新设备失败：${err.message}`);
    }
  });

  document.getElementById("btn-fetch-firmware").addEventListener("click", async () => {
    resetProgress();
    setProgressBusy(true, "正在获取蓝牙冷启动固件…");
    try {
      await api("/api/setup/firmware-fetch", { method: "POST", body: JSON.stringify({}) });
    } catch (e) {
      setProgressBusy(false, "获取固件失败");
      showToast(e.message);
    }
  });

  document.getElementById("btn-import-firmware").addEventListener("click", () => {
    document.getElementById("input-firmware-file")?.click();
  });

  document.getElementById("input-firmware-file").addEventListener("change", async (e) => {
    const inp = e.currentTarget;
    const file = inp.files && inp.files[0];
    inp.value = "";
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      showToast("固件文件超过 2 MB 上限");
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
      showToast(`已导入固件：${(res.saved || [file.name]).join("、")}`);
    } catch (err) {
      showToast(`导入失败：${err.message}`);
    }
  });

  document.getElementById("btn-restore-bt").addEventListener("click", async () => {
    const isMac = isMacPlatform();
    const ok = await askConfirm(
      isMac ? "取消选择蓝牙适配器" : "恢复原厂蓝牙驱动",
      isMac
        ? "将清除当前选择的蓝牙适配器并暂停连接（macOS 无需修改系统驱动）。是否继续？"
        : "将把当前接管的蓝牙适配器恢复为原厂/系统驱动，期间遥控器连接会暂停。是否继续？",
      isMac ? "取消选择" : "恢复驱动"
    );
    if (!ok) return;
    resetProgress();
    setProgressBusy(true, isMac ? "正在取消选择适配器…" : "正在恢复原厂蓝牙驱动…");
    try {
      await api("/api/setup/winusb-restore", {
        method: "POST",
        body: JSON.stringify({ instance_id: appState.config.dongle_instance_id }),
      });
    } catch (e) {
      setProgressBusy(false, "恢复失败");
      showToast(e.message);
    }
  });

  document.getElementById("btn-clear-bond").addEventListener("click", async () => {
    const ok = await askConfirm(
      "清除配对并重新配对",
      "将删除本地保存的配对密钥并重新扫描。请同时按住遥控器「主页键 + 菜单键」进入配对模式。",
      "清除并重配"
    );
    if (!ok) return;
    try {
      await api("/api/actions/clear-bond", { method: "POST" });
      showToast("已清除配对记录，正在等待遥控器配对");
    } catch (err) {
      showToast(`清除配对失败：${err.message}`);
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

  document.getElementById("btn-refresh-logs").addEventListener("click", refreshLogs);
  document.getElementById("btn-open-datadir").addEventListener("click", () => {
    api("/api/actions/open-data-dir", { method: "POST" }).catch(() => {});
  });
  document.getElementById("btn-open-pluginsdir").addEventListener("click", () => {
    api("/api/actions/open-plugins-dir", { method: "POST" }).catch(() => {});
  });
  document.getElementById("btn-copy-diagnostics").addEventListener("click", async () => {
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
      showToast("已复制脱敏 AI 硬件诊断报告，可直接粘贴给你的 AI");
    } catch (err) {
      showToast(`生成诊断报告失败：${err.message}`);
    }
  });

  // SSE stream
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
      const pct = Math.min(100, Math.round((level || 0) * 100));
      const vuBar = document.getElementById("vu-bar");
      if (vuBar) vuBar.value = pct;
      document.getElementById("vu-text").textContent = `${pct}%`;
    });
    es.addEventListener("raw_key", (e) => {
      const { token, pressed } = JSON.parse(e.data);
      const escaped = esc(token);
      document.querySelectorAll(`[data-token="${escaped}"]`).forEach((el) => {
        el.classList.toggle("is-active", Boolean(pressed));
      });
      const row = document.querySelector(`tr[data-token="${escaped}"]`);
      if (row) row.classList.toggle("is-highlighted", Boolean(pressed));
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
        setProgressBusy(false, res.ok ? "操作完成" : "操作未完成");
        appendProgress(res.ok ? "✔ 操作完成" : `✘ 失败：${res.error || "未知错误"}`);
        showToast(res.ok ? "操作完成" : `操作失败：${res.error || "未知错误"}`);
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
    try {
      appState = await api("/api/state?refresh=1");
      renderLiveState();
      refreshLogs().catch(() => {});
      if (appState.needs_setup) {
        selectTab(document.getElementById("tab-setup"));
      }
      // Optional deep-link tab param for automated checks / tray shortcuts
      const wantTab = qs.get("tab");
      if (wantTab) {
        const target = document.getElementById(`tab-${wantTab}`);
        if (target) selectTab(target);
      }
      connectEvents();
    } catch (err) {
      showToast(`连接本地服务失败：${err.message}`);
    }
  }

  init();
})();
