(() => {
  const qs = new URLSearchParams(window.location.search);
  const TOKEN = qs.get("token") || "";

  const STATUS_TEXT = {
    starting: "正在启动蓝牙…",
    scanning: "等待遥控器唤醒",
    connecting: "正在连接…",
    connected: "已连接",
    recording: "正在语音输入",
    always_on: "麦克风常开收音中",
    paused: "已暂停（维护中）",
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
    { label: "截图 (Win+Shift+S)", keys: ["lwin", "lshift", "s"] },
  ];

  const KEY_DISPLAY = {
    lctrl: "LCtrl",
    rctrl: "RCtrl",
    ctrl: "Ctrl",
    lalt: "LAlt",
    ralt: "RAlt",
    alt: "Alt",
    lshift: "LShift",
    rshift: "RShift",
    shift: "Shift",
    lwin: "LWin",
    rwin: "RWin",
    win: "Win",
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
    apps: "Apps",
    vol_up: "音量+",
    vol_down: "音量−",
    vol_mute: "静音",
    "sticky:lalt+tab": "智能连按 Alt+Tab",
    "sticky:lctrl+tab": "智能连按 Ctrl+Tab",
    play_pause: "播放/暂停",
    next_track: "下一曲",
    prev_track: "上一曲",
  };

  function codeToMisayKey(code) {
    const fixed = {
      ControlLeft: "lctrl",
      ControlRight: "rctrl",
      AltLeft: "lalt",
      AltRight: "ralt",
      ShiftLeft: "lshift",
      ShiftRight: "rshift",
      MetaLeft: "lwin",
      MetaRight: "rwin",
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

  let appState = null;
  let recordingTarget = null; // { type: "mapping", token } | { type: "custom_voice" }
  let recordedCombo = [];
  let customDraftKeys = [];
  let lastRawToken = null;
  let pendingConfirm = null;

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
    el.innerHTML = `<span></span><button type="button" class="toast-close" aria-label="关闭通知">×</button>`;
    el.querySelector("span").textContent = message;
    el.querySelector(".toast-close").addEventListener("click", () => el.remove());
    region.appendChild(el);
    setTimeout(() => {
      if (el.isConnected && !el.contains(document.activeElement)) el.remove();
    }, 4200);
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

  function renderKbdGroup(container, keys) {
    container.innerHTML = "";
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
    grid.innerHTML = "";
    const cur = appState.config.mic_mode || "hold";
    Object.entries(appState.mic_modes).forEach(([key, meta]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.setAttribute("aria-pressed", String(cur === key));
      btn.innerHTML = `<span class="preset-name"></span><span class="preset-desc"></span>`;
      btn.querySelector(".preset-name").textContent = meta.label || key;
      btn.querySelector(".preset-desc").textContent = meta.desc || "";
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
    grid.innerHTML = "";
    const cur = appState.config.voice_preset;
    Object.entries(appState.presets).forEach(([key, meta]) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-card";
      btn.setAttribute("aria-pressed", String(cur === key));
      const modeDesc = meta.mode === "audio_only" ? "不发送快捷键" : (meta.mode === "tap" ? "点按切换" : "按住触发");
      const keyDesc = (meta.keys || []).map((k) => KEY_DISPLAY[k] || k.toUpperCase()).join("+");
      btn.innerHTML = `<span class="preset-name"></span><span class="preset-desc"></span>`;
      btn.querySelector(".preset-name").textContent = meta.short_label || meta.label;
      btn.querySelector(".preset-desc").textContent = keyDesc ? `${keyDesc} · ${modeDesc}` : modeDesc;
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
    cBtn.innerHTML = `<span class="preset-name">自定义快捷键</span><span class="preset-desc"></span>`;
    cBtn.querySelector(".preset-desc").textContent = cv.keys?.length
      ? `${cv.keys.map((k) => KEY_DISPLAY[k] || k.toUpperCase()).join("+")} · ${cv.mode === "tap" ? "点按" : "按住"}`
      : "点击录制任意快捷键";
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
    tbody.innerHTML = "";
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
      tdName.innerHTML = `<strong></strong><div class="mono muted-text" style="font-size:11px"></div>`;
      tdName.querySelector("strong").textContent = BUTTON_LABELS[token] || "未命名按键";
      tdName.querySelector("div").textContent = token;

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
      ACTION_OPTIONS.forEach((opt, i) => {
        const o = document.createElement("option");
        o.value = String(i);
        o.textContent = opt.label;
        sel.appendChild(o);
      });
      sel.addEventListener("change", async () => {
        const opt = ACTION_OPTIONS[Number(sel.value)];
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

  function renderSetup() {
    if (!appState) return;
    const vb = appState.vbcable || {};
    const vbBadge = document.getElementById("wiz-vb-badge");
    vbBadge.className = vb.installed ? "badge badge-ok" : "badge badge-pending";
    vbBadge.textContent = vb.installed ? "已就绪" : "未安装";
    const vbBtn = document.getElementById("btn-install-vbcable");
    if (vbBtn) {
      vbBtn.textContent = vb.bundled_zip ? "一键安装内置 VB-CABLE" : "一键下载并安装 VB-CABLE";
    }
    document.getElementById("wiz-vb-details").textContent = vb.installed
      ? `默认播放：${vb.default_render?.name || "—"}（${vb.speaker_protected ? "已保护未劫持" : "⚠ 请勿设为 CABLE"}） · 默认录音：${vb.default_capture?.name || "—"}`
      : (vb.bundled_zip
        ? "已检测到离线驱动包，点击下方按钮即可静默安装"
        : "尚未安装（点击下方按钮将自动从 VB-Audio 官方源下载并静默安装）");

    const dongles = appState.dongles || [];
    const bleActive = ["scanning", "connecting", "connected", "recording", "always_on"].includes(appState.ble?.status);
    const hasWinusb = dongles.some((d) => d.is_winusb && (d.open_rw_ok || bleActive));
    const btBadge = document.getElementById("wiz-bt-badge");
    btBadge.className = hasWinusb ? "badge badge-ok" : "badge badge-pending";
    btBadge.textContent = hasWinusb ? "WinUSB 已接管" : "待接管";

    const dList = document.getElementById("dongle-list");
    dList.innerHTML = "";
    if (!dongles.length) {
      dList.innerHTML = `<div class="muted-text">未检测到可用的 USB 蓝牙适配器。</div>`;
    } else {
      dongles.forEach((d) => {
        const isInUseOk = d.is_winusb && (d.open_rw_ok || (bleActive && d.instance_id.toUpperCase() === (appState.config.dongle_instance_id || "").toUpperCase()));
        const item = document.createElement("div");
        item.className = "dongle-item";
        const info = document.createElement("div");
        info.className = "dongle-info";
        info.innerHTML = `<strong></strong><span class="mono"></span>`;
        info.querySelector("strong").textContent = `${d.name}${d.chip_hint ? ` · ${d.chip_hint}` : ""}`;
        info.querySelector("span").textContent = `${d.instance_id} · 驱动: ${d.service || d.inf || "未知"}${d.is_winusb ? (isInUseOk ? (d.open_rw_ok ? " · WinUSB 可读写" : " · 运行中已独占") : " · 需重启接口") : ""}`;

        const act = document.createElement("button");
        act.type = "button";
        act.className = d.is_winusb ? "btn btn-secondary btn-sm" : "btn btn-primary btn-sm";
        act.textContent = d.is_winusb ? "已接管" : "接管此蓝牙棒";
        act.disabled = isInUseOk;
        act.addEventListener("click", async () => {
          const ok = await askConfirm(
            "确认接管蓝牙适配器",
            `将把「${d.name}」切换到官方 WinUSB 驱动供小米遥控器独占使用（不影响 Wi-Fi 和有线网卡，可随时一键恢复原厂驱动）。`,
            "确认接管"
          );
          if (!ok) return;
          resetProgress();
          try {
            await api("/api/setup/winusb-takeover", {
              method: "POST",
              body: JSON.stringify({ instance_id: d.instance_id }),
            });
          } catch (err) {
            showToast(`操作失败：${err.message}`);
          }
        });
        item.append(info, act);
        dList.appendChild(item);
      });
    }

    const fwEl = document.getElementById("wiz-fw-details");
    if (fwEl) {
      const fw = appState.firmware || {};
      const files = fw.files || [];
      if (files.length) {
        const summary = files.slice(0, 4).map((f) => `${f.name} (${Math.max(1, Math.round((f.size || 0) / 1024))} KB)`).join("、");
        fwEl.textContent = `蓝牙冷启动固件缓存：已缓存 ${summary}${files.length > 4 ? ` 等 ${files.length} 个文件` : ""}`;
      } else {
        fwEl.textContent = "蓝牙冷启动固件：尚未缓存（接管时自动从本机驱动库提取，缺失时自动从 linux-firmware 在线获取）";
      }
    }

    const ble = appState.ble || {};
    const pairBadge = document.getElementById("wiz-pair-badge");
    const pairedOk = ble.status === "connected" || ble.status === "recording" || ble.status === "always_on";
    pairBadge.className = pairedOk ? "badge badge-ok" : "badge badge-pending";
    pairBadge.textContent = pairedOk ? "已连接" : (appState.bond_exists ? "已配对（待唤醒）" : "未配对");
    document.getElementById("wiz-pair-details").textContent =
      `目标遥控器：${appState.config.target_address || "未绑定（将自动扫描小米遥控器）"} · 配对密钥：${appState.bond_exists ? "已保存" : "无"} · 状态：${STATUS_TEXT[ble.status] || ble.status}`;

    const repoLink = document.getElementById("link-github-repo");
    if (repoLink && appState.repo_url) {
      repoLink.href = appState.repo_url;
    }

    const plgEl = document.getElementById("plugins-summary");
    if (plgEl && appState.plugins) {
      const fw = (appState.plugins.firmware || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const rm = (appState.plugins.remotes || []).map((p) => `${p.name}(${p.source === "user" ? "用户" : "内置"})`).join("、");
      const errs = appState.plugins.errors || [];
      plgEl.textContent = `固件插件：${fw || "无"} ｜ 遥控器插件：${rm || "无"}${errs.length ? ` ｜ ⚠ 加载失败 ${errs.length} 个` : ""}`;
    }
  }

  function renderLiveState() {
    if (!appState) return;
    const ble = appState.ble || {};
    const pill = document.getElementById("conn-pill");
    pill.className = `status-pill status-${ble.status || "scanning"}`;
    document.getElementById("conn-text").textContent = STATUS_TEXT[ble.status] || ble.status;

    const bat = document.getElementById("battery-pill");
    if (ble.battery_pct !== null && ble.battery_pct !== undefined) {
      bat.hidden = false;
      bat.textContent = `电量 ${ble.battery_pct}%`;
    } else {
      bat.hidden = true;
    }

    document.getElementById("stat-frames").textContent = String(ble.frames_total || 0);
    document.getElementById("stat-drops").textContent = String(ble.drops_total || 0);
    document.getElementById("stat-preset").textContent = appState.active_preset?.short_label || appState.active_preset?.label || "—";
    document.getElementById("audio-dev-label").textContent = appState.audio_ready
      ? appState.audio_device
      : "未就绪（请前往安装向导）";

    const gain = Number(appState.config.audio_gain ?? 1.2);
    document.getElementById("slider-gain").value = String(gain);
    document.getElementById("gain-value").textContent = `${gain.toFixed(1)}x`;

    const tail = appState.config.voice_tail_ms ?? appState.active_preset?.tail_ms ?? 250;
    document.getElementById("slider-tail").value = String(tail);
    document.getElementById("tail-value").textContent = `${tail} ms`;

    document.getElementById("chk-keymap").checked = Boolean(appState.config.enable_key_mapping);
    document.getElementById("chk-autostart").checked = Boolean(appState.autostart);

    renderMicModes();
    renderPresets();
    if (!recordingTarget) renderMappings();
    renderSetup();
  }

  function resetProgress() {
    const box = document.getElementById("setup-progress-box");
    const pre = document.getElementById("setup-progress-text");
    box.hidden = false;
    pre.textContent = "";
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

  // Remote visual click -> scroll row
  document.querySelectorAll("[data-token]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tok = btn.dataset.token;
      const row = document.querySelector(`tr[data-token="${tok}"]`);
      if (row) {
        row.scrollIntoView({ behavior: "smooth", block: "center" });
        row.classList.add("is-highlighted");
        setTimeout(() => row.classList.remove("is-highlighted"), 1200);
      }
    });
  });

  // Wire controls
  document.getElementById("btn-reconnect").addEventListener("click", async () => {
    await api("/api/actions/reconnect", { method: "POST" }).catch((e) => showToast(e.message));
    showToast("已发起重新连接");
  });
  document.getElementById("btn-pair-reconnect").addEventListener("click", async () => {
    await api("/api/actions/reconnect", { method: "POST" }).catch((e) => showToast(e.message));
    showToast("已开始扫描 / 重连遥控器");
  });
  document.getElementById("btn-test-tone").addEventListener("click", async () => {
    try {
      await api("/api/actions/test-tone", { method: "POST" });
      showToast("已向 CABLE Input 播放 1 秒 440Hz 测试音");
    } catch (e) {
      showToast(e.message);
    }
  });
  document.getElementById("btn-wiz-test-mic").addEventListener("click", () => {
    document.getElementById("btn-test-tone").click();
  });
  document.getElementById("btn-set-default-mic").addEventListener("click", async () => {
    try {
      const r = await api("/api/actions/set-default-mic", { method: "POST" });
      appState.vbcable = r.vbcable;
      renderSetup();
      showToast("已将 CABLE Output 设为默认麦克风");
    } catch (e) {
      showToast(e.message);
    }
  });
  document.getElementById("btn-wiz-set-mic").addEventListener("click", () => {
    document.getElementById("btn-set-default-mic").click();
  });

  document.getElementById("slider-gain").addEventListener("input", (e) => {
    document.getElementById("gain-value").textContent = `${Number(e.target.value).toFixed(1)}x`;
  });
  document.getElementById("slider-gain").addEventListener("change", async (e) => {
    await api("/api/config", { method: "POST", body: JSON.stringify({ audio_gain: Number(e.target.value) }) });
  });

  document.getElementById("slider-tail").addEventListener("input", (e) => {
    document.getElementById("tail-value").textContent = `${e.target.value} ms`;
  });
  document.getElementById("slider-tail").addEventListener("change", async (e) => {
    await api("/api/config", { method: "POST", body: JSON.stringify({ voice_tail_ms: Number(e.target.value) }) });
  });

  document.getElementById("chk-keymap").addEventListener("change", async (e) => {
    await api("/api/config", { method: "POST", body: JSON.stringify({ enable_key_mapping: e.target.checked }) });
    showToast(e.target.checked ? "已启用按键映射" : "已暂停按键映射");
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
  });

  document.getElementById("btn-reset-mappings").addEventListener("click", async () => {
    const ok = await askConfirm("恢复默认按键映射", "将清空所有自定义按键设置并恢复为默认配置，是否继续？", "恢复默认");
    if (!ok) return;
    const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ reset: true }) });
    appState.config.button_mappings = r.button_mappings;
    if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
    renderMappings();
    showToast("已恢复默认按键映射");
  });

  document.getElementById("btn-add-raw-key").addEventListener("click", async () => {
    if (!lastRawToken) return;
    const r = await api("/api/mappings", { method: "POST", body: JSON.stringify({ token: lastRawToken, keys: [] }) });
    appState.config.button_mappings = r.button_mappings;
    if (r.button_hold_behaviors) appState.button_hold_behaviors = r.button_hold_behaviors;
    renderMappings();
    const row = document.querySelector(`tr[data-token="${lastRawToken}"]`);
    if (row) row.scrollIntoView({ behavior: "smooth", block: "center" });
    showToast(`已添加 ${lastRawToken} 到映射列表`);
  });

  document.getElementById("btn-install-vbcable").addEventListener("click", async () => {
    resetProgress();
    try {
      await api("/api/setup/vbcable-install", { method: "POST" });
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("btn-refresh-dongles").addEventListener("click", async () => {
    const r = await api("/api/setup/dongles", { method: "POST" });
    appState.dongles = r.dongles;
    renderSetup();
    showToast("已刷新 USB 蓝牙设备列表");
  });

  document.getElementById("btn-fetch-firmware").addEventListener("click", async () => {
    resetProgress();
    try {
      await api("/api/setup/firmware-fetch", { method: "POST", body: JSON.stringify({}) });
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("btn-import-firmware").addEventListener("click", () => {
    const inp = document.getElementById("input-firmware-file");
    if (inp) inp.click();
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
    const ok = await askConfirm(
      "恢复原厂蓝牙驱动",
      "将把当前接管的蓝牙适配器恢复为原厂/系统驱动，期间遥控器连接会暂停。是否继续？",
      "恢复驱动"
    );
    if (!ok) return;
    resetProgress();
    try {
      await api("/api/setup/winusb-restore", {
        method: "POST",
        body: JSON.stringify({ instance_id: appState.config.dongle_instance_id }),
      });
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("btn-clear-bond").addEventListener("click", async () => {
    const ok = await askConfirm(
      "清除配对并重新配对",
      "将删除本地保存的配对密钥并重新扫描。请按住遥控器「主页键 + 菜单键」进入配对模式。",
      "清除并重配"
    );
    if (!ok) return;
    await api("/api/actions/clear-bond", { method: "POST" });
    showToast("已清除配对记录，正在等待遥控器配对");
  });

  async function refreshLogs() {
    const r = await api("/api/logs");
    document.getElementById("log-viewer").textContent = (r.lines || []).join("\n") || "（暂无日志）";
    const lv = document.getElementById("log-viewer");
    lv.scrollTop = lv.scrollHeight;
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
    const es = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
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
      document.getElementById("vu-fill").style.width = `${pct}%`;
      document.getElementById("vu-text").textContent = `${pct}%`;
      document.getElementById("vu-bar-wrap").setAttribute("aria-valuenow", String(pct));
    });
    es.addEventListener("raw_key", (e) => {
      const { token, pressed } = JSON.parse(e.data);
      document.querySelectorAll(`[data-token="${token}"]`).forEach((el) => {
        el.classList.toggle("is-active", Boolean(pressed));
      });
      const row = document.querySelector(`tr[data-token="${token}"]`);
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
        appendProgress(res.ok ? "✔ 操作完成" : `✘ 失败：${res.error || "未知错误"}`);
        showToast(res.ok ? "驱动操作完成" : `操作失败：${res.error || "未知错误"}`);
        appState = await api("/api/state?refresh=1");
        renderLiveState();
      }
    });
    es.onerror = () => {
      es.close();
      setTimeout(connectEvents, 2000);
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
      connectEvents();
    } catch (err) {
      showToast(`连接本地服务失败：${err.message}`);
    }
  }

  init();
})();
