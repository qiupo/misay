(() => {
  const MIC_MODE_COPY = {
    hold: {
      title: "按住说话，松手停流（默认省电）",
      desc: "像对讲机一样扣住语音键开口，松开后自动带一小段尾音缓冲再停流，避免吞掉最后一个字。",
    },
    toggle: {
      title: "点一下一直收音，再点一下立刻结束",
      desc: "内置 ToggleKeyMachine 状态机，专门适配小米 4S 固件在持续收音时只发 rid=5:00 的怪脾气，手指不用一直死按着。",
    },
    always_on: {
      title: "连上就保持常开，随时直接张嘴说话",
      desc: "麦克风持续往 CABLE Input 推送 48 kHz 音频，适合把遥控器搁在键盘边随手就聊，耗电略高一点。",
    },
  };

  const AI_PROMPTS = {
    dongle: `我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），再根据下面的硬件诊断报告，帮我写一个放到 %LOCALAPPDATA%\\Misay\\plugins\\firmware\\ 的单文件 FirmwareProvider 插件，让我的蓝牙适配器能够正常初始化和冷启动恢复，无需重新打包 Misay.exe。

（在这里粘贴从 Misay 控制面板复制的硬件诊断报告）`,
    remote: `我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），我想接入另一款蓝牙语音遥控器。请告诉我如何先抓取它的 GATT/Report 描述，再帮我生成一个放到 %LOCALAPPDATA%\\Misay\\plugins\\remotes\\ 的单文件 RemoteProfile 插件（含按键映射与语音开关逻辑）。

（在这里粘贴从 Misay 控制面板复制的硬件诊断报告）`,
    port: `请先读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 和 docs/AI_ADAPTATION_GUIDE.md（特别是第 3 节跨平台替换表），帮我在 macOS（BlackHole）或 Linux（PipeWire）上复用 Misay 的核心 mSBC 解码与 ToggleKeyMachine 状态机，给出最小可运行方案。`,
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

  // Interactive AI Prompt Switcher & Copy Button
  const promptBtns = Array.from(document.querySelectorAll("[data-prompt-key]"));
  const promptText = document.getElementById("prompt-preview");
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
        copyBtn.textContent = "已复制提示词";
        if (copyStatus) copyStatus.textContent = "已复制到剪贴板，连同诊断报告一起发给你的 AI 即可。";
        setTimeout(() => {
          copyBtn.textContent = "复制这段提示词";
        }, 2200);
      } catch {
        if (copyStatus) copyStatus.textContent = "复制失败，请手动选中上方文本框内容复制。";
      }
    });
  }

  // IntersectionObserver fallback only where CSS view-timeline is unsupported
  if (
    typeof CSS !== "undefined" &&
    !CSS.supports("(animation-timeline: view()) and (animation-range: entry)") &&
    window.matchMedia("(prefers-reduced-motion: no-preference)").matches
  ) {
    const items = Array.from(document.querySelectorAll(".reveal"));
    if (items.length && "IntersectionObserver" in window) {
      items.forEach((el) => el.classList.add("is-fallback-hidden"));
      const observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (entry.isIntersecting) {
              entry.target.classList.add("is-fallback-visible");
              observer.unobserve(entry.target);
            }
          }
        },
        { threshold: 0.12 }
      );
      items.forEach((el) => observer.observe(el));
    }
  }
})();
