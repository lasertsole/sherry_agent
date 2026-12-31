(() => {
  const I18N = {
    en: {
      title: "Sherry · A companion that remembers, and gets things done",
      "nav.features": "Features",
      "nav.architecture": "Architecture",
      "nav.quickstart": "Quick start",
      "nav.privacy": "Privacy",
      "hero.badge": "Open Source · MIT · Runs on your machine",
      "hero.title": "More than a chatbot.<br /><em>A companion that gets things done.</em>",
      "hero.lead": "Sherry (橘雪莉) keeps a consistent persona, remembers what matters across sessions, and can actually work with your files, browser and terminal — from one local desktop app.",
      "hero.download": "Download Sherry",
      "hero.source": "Run from source",
      "stat.local": "Local-first",
      "stat.langs": "UI languages",
      "stat.license": "License",
      "mock.online": "Local backend",
      "mock.chat": "Conversation",
      "mock.memory": "Memory",
      "mock.tasks": "Task list",
      "mock.files": "Files",
      "mock.settings": "Settings",
      "mock.persona": "Tachibana Sherry",
      "mock.userMsg": "Can you summarise this repo and add a short section to the README?",
      "mock.memoryChip": "recalled 2 memories",
      "mock.agentMsg": "On it — I remember you prefer concise Chinese docs. I'll scan the structure, draft the section, and keep the existing style intact.",
      "mock.taskTitle": "TaskFlow · 3 steps",
      "mock.step1": "Inspect repository structure",
      "mock.step2": "Draft README section",
      "mock.step3": "Apply patch & verify",
      "mock.placeholder": "Message Sherry…",
      "mock.workbench": "Workbench",
      "mock.graph": "Knowledge graph",
      "mock.terminal": "Terminal · sandbox",
      "mock.floatA": "Layered memory",
      "mock.floatASub": "Never forgets what matters",
      "mock.floatB": "Sandbox & HITL",
      "mock.floatBSub": "You stay in control",
      "features.kicker": "WHAT SHE CAN DO",
      "features.title": "A persona with real hands",
      "features.sub": "Everything runs locally. She keeps her character, remembers your context, and takes real action when a task calls for it.",
      "f1.t": "In-character conversation",
      "f1.d": "Voice, habits, boundaries and backstory stay consistent across long, continuous sessions.",
      "f2.t": "Long-term memory",
      "f2.d": "Remembers you and your projects, recalls on demand, and carries context across restarts.",
      "f3.t": "Skills that grow",
      "f3.d": "Built-in skills for coding, research, docs, media and scheduling — plus skills she learns herself.",
      "f4.t": "Delegates real work",
      "f4.d": "Plans a visible task list, splits steps, and runs subagents in parallel when it helps.",
      "f5.t": "Desktop-native",
      "f5.d": "Read and edit project files, browse the web, run terminal commands, inspect Git, sketch on a whiteboard.",
      "f6.t": "Multimodal",
      "f6.d": "Send images, audio, video or documents — she sees, transcribes, and generates media too.",
      "f7.t": "Proactive follow-up",
      "f7.d": "Scheduled jobs and heartbeat checks follow up on long-running work without being nudged.",
      "f8.t": "Channels & autonomy",
      "f8.d": "Desktop app as the main home, with a QQ channel adapter and a reproducible skill system.",
      "arch.kicker": "UNDER THE HOOD",
      "arch.title": "Built for depth, not demos",
      "arch.sub": "A local-first architecture combining graph memory, orchestrated agents, and an OS-level sandbox.",
      "arch.n1t": "Desktop / QQ",
      "arch.n1d": "Nuxt 4 · Tauri 2",
      "arch.n2t": "TaskFlow",
      "arch.n2d": "Plans & subagents",
      "arch.n3t": "Memory engine",
      "arch.n3d": "Graph · semantic recall",
      "arch.n4t": "Sandbox",
      "arch.n4d": "Tools · HITL gates",
      "quick.kicker": "GET STARTED IN MINUTES",
      "quick.title": "Make Sherry yours",
      "quick.sub": "Download a release, or run straight from the source.",
      "quick.tabDesktop": "Desktop app",
      "quick.tabSource": "From source",
      "quick.d1": "Download the latest installer for Windows, macOS or Linux from GitHub Releases.",
      "quick.d2": "Pick a persona preset — or keep the default Sherry (橘雪莉).",
      "quick.d3": "Open <strong>Settings → Model Config</strong>, enter your provider, model, API key and a context window of at least <strong>200,000 tokens</strong>.",
      "quick.d4": "Start chatting. Web search (Tavily / SearXNG) and local models are optional.",
      "quick.releases": "View releases →",
      "quick.copy": "Copy",
      "priv.kicker": "YOUR DATA STAYS YOURS",
      "priv.title": "Local by design",
      "priv.text": "Conversations, memory, learned skills, logs and settings live in your OS app-data directory — never in the install folder. There is no Sherry account and no required cloud service. API keys go only to the providers you configure.",
      "cta.title": "Ready to meet Sherry?",
      "cta.sub": "Star the repo, browse the docs, or jump straight into the source.",
      "cta.wiki": "Wiki ↗",
      "footer.made": "Made for long conversations and real work."
    },
    zh: {
      title: "Sherry（橘雪莉）· 记得你，也真能干活的 AI 伙伴",
      "nav.features": "能力",
      "nav.architecture": "架构",
      "nav.quickstart": "快速开始",
      "nav.privacy": "隐私",
      "hero.badge": "开源 · MIT · 完全运行在本机",
      "hero.title": "不只陪你聊天。<br /><em>一个真能替你动手的伙伴。</em>",
      "hero.lead": "Sherry（橘雪莉）拥有稳定人设、跨会话的长期记忆，还能在你的电脑上读写文件、浏览网页、操作终端——一切都在本地桌面应用中完成。",
      "hero.download": "下载 Sherry",
      "hero.source": "从源码运行",
      "stat.local": "本地优先",
      "stat.langs": "界面语言",
      "stat.license": "开源协议",
      "mock.online": "本地后端",
      "mock.chat": "会话",
      "mock.memory": "记忆",
      "mock.tasks": "任务清单",
      "mock.files": "文件",
      "mock.settings": "设置",
      "mock.persona": "橘雪莉",
      "mock.userMsg": "帮我梳理一下这个仓库，并在 README 里补一小段介绍？",
      "mock.memoryChip": "已召回 2 条记忆",
      "mock.agentMsg": "收到～我记得你喜欢简洁的中文文档。我先扫一遍项目结构，拟好这一段，再保持原有风格补进去。",
      "mock.taskTitle": "TaskFlow · 3 个步骤",
      "mock.step1": "检查仓库结构",
      "mock.step2": "撰写 README 段落",
      "mock.step3": "应用改动并校验",
      "mock.placeholder": "给 Sherry 发消息…",
      "mock.workbench": "工作台",
      "mock.graph": "知识图谱",
      "mock.terminal": "终端 · 沙箱",
      "mock.floatA": "分层长期记忆",
      "mock.floatASub": "重要的事不会忘",
      "mock.floatB": "沙箱与人工确认",
      "mock.floatBSub": "始终由你掌控",
      "features.kicker": "她能做什么",
      "features.title": "有性格，也有手脚",
      "features.sub": "一切都在本地运行。她保持角色一致、记住你的上下文，并在任务需要时真正动手执行。",
      "f1.t": "沉浸式角色对话",
      "f1.d": "语气、习惯、边界与背景故事在长期连续对话中始终保持一致。",
      "f2.t": "长期记忆",
      "f2.d": "记住关于你和你项目的事，按需回忆，重启与跨会话后依旧保留。",
      "f3.t": "会成长的技能",
      "f3.d": "内置编程、研究、文档、影音与定时任务等技能，还能从完成的工作中学习新技能。",
      "f4.t": "拆解并委派任务",
      "f4.d": "先制定可见的任务清单，拆分步骤，必要时并行运行子代理。",
      "f5.t": "桌面原生",
      "f5.d": "读写项目文件、浏览网页、运行终端命令、查看 Git 历史、在白板上画图，都在同一窗口。",
      "f6.t": "多模态",
      "f6.d": "发送图片、音频、视频或文档；她能理解、转写，也能生成媒体内容。",
      "f7.t": "主动跟进",
      "f7.d": "定时任务与心跳检查让无人催促时也能跟进长期工作与日常安排。",
      "f8.t": "渠道与自主性",
      "f8.d": "桌面应用为主入口，另提供 QQ 渠道适配与可复用的技能体系。",
      "arch.kicker": "技术内核",
      "arch.title": "为深度使用而设计",
      "arch.sub": "本地优先架构，融合图谱记忆、任务编排与操作系统级沙箱。",
      "arch.n1t": "桌面 / QQ",
      "arch.n1d": "Nuxt 4 · Tauri 2",
      "arch.n2t": "TaskFlow",
      "arch.n2d": "计划与子代理",
      "arch.n3t": "记忆引擎",
      "arch.n3d": "图谱 · 语义召回",
      "arch.n4t": "安全沙箱",
      "arch.n4d": "工具 · 人工确认",
      "quick.kicker": "几分钟即可上手",
      "quick.title": "让 Sherry 成为你的伙伴",
      "quick.sub": "下载安装包，或直接从源码运行。",
      "quick.tabDesktop": "桌面应用",
      "quick.tabSource": "源码运行",
      "quick.d1": "从 GitHub Releases 下载 Windows、macOS 或 Linux 的最新安装包。",
      "quick.d2": "选择一个预设角色，或直接使用默认的 Sherry（橘雪莉）。",
      "quick.d3": "打开 <strong>设置 → 模型配置</strong>，填写提供商、模型名、API Key，以及至少 <strong>200,000 tokens</strong> 的上下文窗口。",
      "quick.d4": "开始聊天。联网搜索（Tavily / SearXNG）与本地模型均为可选项。",
      "quick.releases": "查看 Releases →",
      "quick.copy": "复制",
      "priv.kicker": "你的数据只属于你",
      "priv.title": "本地优先，天生如此",
      "priv.text": "会话、记忆、学到的技能、日志和配置都保存在操作系统应用数据目录，而非安装目录。无需注册 Sherry 账号，也不依赖任何云端服务；API Key 只会发送给你配置的服务商。",
      "cta.title": "准备好认识 Sherry 了吗？",
      "cta.sub": "给仓库点个 Star，翻翻文档，或直接读源码。",
      "cta.wiki": "Wiki ↗",
      "footer.made": "为长久陪伴与真正的工作而生。"
    }
  };

  let lang = localStorage.getItem("sherry-pages-lang") === "zh" ? "zh" : "en";

  function applyLang(next) {
    lang = next;
    localStorage.setItem("sherry-pages-lang", lang);
    const dict = I18N[lang];
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
    document.title = dict.title;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      const value = dict[key];
      if (value === undefined) return;
      if (key === "hero.title" || key === "quick.d3") el.innerHTML = value;
      else el.textContent = value;
    });
    const toggle = document.getElementById("langToggle");
    if (toggle) toggle.textContent = lang === "en" ? "中文" : "EN";
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("sherry-pages-theme", theme);
  }

  const savedTheme = localStorage.getItem("sherry-pages-theme");
  if (savedTheme === "light" || savedTheme === "dark") applyTheme(savedTheme);
  else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) applyTheme("light");

  applyLang(lang);

  document.getElementById("langToggle")?.addEventListener("click", () => applyLang(lang === "en" ? "zh" : "en"));
  document.getElementById("themeToggle")?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme");
    applyTheme(current === "dark" ? "light" : "dark");
  });

  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      tab.classList.add("active");
      document.getElementById("panel-" + tab.dataset.tab)?.classList.add("active");
    });
  });

  document.querySelectorAll(".copy-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const code = document.getElementById(btn.dataset.copy);
      if (!code) return;
      try {
        await navigator.clipboard.writeText(code.innerText);
        const original = btn.textContent;
        btn.textContent = lang === "zh" ? "已复制 ✓" : "Copied ✓";
        setTimeout(() => { btn.textContent = original; }, 1800);
      } catch { /* clipboard unavailable */ }
    });
  });

  const revealEls = Array.from(document.querySelectorAll(".reveal"));
  if ("IntersectionObserver" in window) {
    revealEls.forEach((el) => el.classList.add("pending"));
    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) { entry.target.classList.add("visible"); io.unobserve(entry.target); }
      });
    }, { threshold: 0.06 });
    revealEls.forEach((el) => io.observe(el));
    // Safety net: never leave sections invisible (e.g. full-page capture, print, or a stalled observer).
    setTimeout(() => revealEls.forEach((el) => el.classList.add("visible")), 1800);
  }
})();
