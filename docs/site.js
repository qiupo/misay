(() => {
  const MIC_MODE_COPY = {
    hold: {
      title: "长按说话（默认）",
      desc: "三款都支持。按住语音键收音，松手时 Misay 可为输入法保留尾音缓冲。",
    },
    toggle: {
      title: "点按开关 · 仅 4S",
      desc: "在 4S 上点一下语音键开始收音，再点一下停止。2 / 2 Pro 受限于 ATVV 按住说话固件（松手即停麦），非软件遗漏；但 Misay 仍可联动点按型语音输入法。",
    },
    always_on: {
      title: "常开麦克风 · 仅 4S",
      desc: "4S 连接后可持续收音，不用按键，但耗电较快。2 / 2 Pro 受限于 ATVV 按住说话固件（松手即停麦，无 Report 4），暂不支持常开。",
    },
  };

  const AIR_MOUSE_LAYER_COPY = {
    semantic: {
      title: "语义磁吸（默认）",
      desc: "扫描当前窗口的按钮、链接、输入框和标签页，按方向键直接瞬移到目标中心，适合浏览器、设置面板与办公软件。",
    },
    quad: {
      title: "四象限二分",
      desc: "屏幕十字框按方向键逐次缩小一半，4～5 次即可命中 4K 屏任意像素，支持返回键撤销栈，适合游戏、画布与无障碍树盲区。",
    },
    glide: {
      title: "惯性微调",
      desc: "短按精调像素，长按按加速度曲线平滑滑屏，配合 OK 长按稳稳拖拽锁定，适合滑块、框选与精细定位。",
    },
  };

  const AI_PROMPTS = {
    dongle: `我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），再根据下面的硬件诊断报告，帮我写一个放到 %LOCALAPPDATA%\\Misay\\plugins\\firmware\\ 的单文件 FirmwareProvider 插件，让我的蓝牙适配器能够正常初始化和冷启动恢复，无需重新打包 Misay.exe。

（在这里粘贴从 Misay 控制面板复制的硬件诊断报告）`,
    remote: `我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），我想接入另一款蓝牙语音遥控器。请告诉我如何先抓取它的 GATT/Report 描述，再帮我生成一个放到 %LOCALAPPDATA%\\Misay\\plugins\\remotes\\ 的单文件 RemoteProfile 插件（含按键映射与语音开关逻辑）。

（在这里粘贴从 Misay 控制面板复制的硬件诊断报告）`,
    port: `请先读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 和 docs/AI_ADAPTATION_GUIDE.md（特别是第 3 节跨平台替换表），帮我在 macOS（BlackHole）或 Linux（PipeWire）上复用 Misay 的核心 mSBC / ATVV IMA-ADPCM 解码与语音状态机，给出最小可运行方案。`,
  };

  // 2-state Theme Toggle (system default vs. opposite literal override)
  const metaScheme = document.querySelector('meta[name="color-scheme"]');
  const themeBtn = document.getElementById("theme-toggle");

  function systemScheme() {
    return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }

  function renderedScheme() {
    const val = metaScheme ? metaScheme.content : "light dark";
    if (val === "dark" || val === "light") return val;
    return systemScheme();
  }

  function applyMetaScheme(value) {
    if (metaScheme) metaScheme.content = value;
  }

  if (themeBtn) {
    themeBtn.addEventListener("click", () => {
      const target = renderedScheme() === "dark" ? "light" : "dark";
      try {
        if (target === systemScheme()) {
          localStorage.removeItem("color-scheme");
          applyMetaScheme("light dark");
        } else {
          localStorage.setItem("color-scheme", target);
          applyMetaScheme(target);
        }
      } catch {
        applyMetaScheme(target === systemScheme() ? "light dark" : target);
      }
    });
  }

  window.addEventListener("storage", (e) => {
    if (e.key === "color-scheme") {
      applyMetaScheme(e.newValue === "light" || e.newValue === "dark" ? e.newValue : "light dark");
    }
  });

  // Interactive Mic Mode Switcher
  const modeBtns = Array.from(document.querySelectorAll("[data-mic-mode]"));
  const modeTitle = document.getElementById("mic-mode-title");
  const modeDesc = document.getElementById("mic-mode-desc");

  modeBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.micMode;
      const copy = MIC_MODE_COPY[key];
      if (!copy) return;
      modeBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      if (modeTitle) modeTitle.textContent = copy.title;
      if (modeDesc) modeDesc.textContent = copy.desc;
    });
  });

  // Interactive Air-Mouse Layer Switcher
  const airMouseBtns = Array.from(document.querySelectorAll("[data-airmouse-layer]"));
  const airMouseTitle = document.getElementById("airmouse-layer-title");
  const airMouseDesc = document.getElementById("airmouse-layer-desc");

  airMouseBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.airmouseLayer;
      const copy = AIR_MOUSE_LAYER_COPY[key];
      if (!copy) return;
      airMouseBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      if (airMouseTitle) airMouseTitle.textContent = copy.title;
      if (airMouseDesc) airMouseDesc.textContent = copy.desc;
    });
  });

  // Interactive AI Prompt Switcher & Copy Button
  const promptBtns = Array.from(document.querySelectorAll("[data-prompt-key]"));
  const promptCode = document.getElementById("prompt-code");
  const promptText = promptCode || document.getElementById("prompt-preview");
  const copyBtn = document.getElementById("btn-copy-prompt");
  const copyStatus = document.getElementById("copy-status");

  let activePromptKey = "dongle";
  if (promptText) {
    promptText.textContent = AI_PROMPTS[activePromptKey];
  }

  promptBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.promptKey;
      if (!AI_PROMPTS[key]) return;
      activePromptKey = key;
      promptBtns.forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      if (promptText) promptText.textContent = AI_PROMPTS[key];
      if (copyStatus) copyStatus.textContent = "";
    });
  });

  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const text = AI_PROMPTS[activePromptKey] || "";
      try {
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
        copyBtn.textContent = "已复制";
        if (copyStatus) copyStatus.textContent = "已复制到剪贴板，与硬件诊断报告一起粘贴给 AI 即可。";
        setTimeout(() => {
          copyBtn.textContent = "复制提示词";
        }, 2000);
      } catch {
        if (copyStatus) copyStatus.textContent = "复制失败，请手动选中上方内容复制。";
      }
    });
  }
})();
