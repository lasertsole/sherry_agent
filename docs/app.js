(() => {
  const I18N = {
    en: {
      label: "EN",
      htmlLang: "en",
      title: "Sherry · A companion that remembers, and gets things done",
      "meta.description": "Sherry (橘雪莉) is an open-source role-playing AI companion with a persistent persona, layered long-term memory, reusable skills, subagents, and a local desktop app.",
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
      "footer.made": "Made for long conversations and real work.",
      copied: "Copied ✓"
    },
    zh: {
      label: "中文",
      htmlLang: "zh-CN",
      title: "Sherry（橘雪莉）· 记得你，也真能干活的 AI 伙伴",
      "meta.description": "Sherry（橘雪莉）是一款开源角色扮演 AI 伙伴，拥有稳定人设、分层长期记忆、可复用技能、多级子代理与本地桌面应用。",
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
      "footer.made": "为长久陪伴与真正的工作而生。",
      copied: "已复制 ✓"
    },
    ko: {
      label: "한국어",
      htmlLang: "ko",
      title: "Sherry(橘雪莉) · 기억하고, 실제로 일을 해내는 AI 동료",
      "meta.description": "Sherry(橘雪莉)는 일관된 페르소나, 계층형 장기 기억, 재사용 가능한 스킬, 서브에이전트, 로컬 데스크톱 앱을 갖춘 오픈 소스 롤플레잉 AI 동료입니다.",
      "nav.features": "기능",
      "nav.architecture": "아키텍처",
      "nav.quickstart": "시작하기",
      "nav.privacy": "프라이버시",
      "hero.badge": "오픈 소스 · MIT · 내 컴퓨터에서 실행",
      "hero.title": "단순한 채팅봇이 아닙니다.<br /><em>실제로 일을 해내는 동료.</em>",
      "hero.lead": "Sherry(橘雪莉)은 일관된 페르소나를 유지하고 세션을 넘어 중요한 기억을 간직합니다. 로컬 데스크톱 앱 하나로 파일, 브라우저, 터미널까지 직접 다룰 수 있습니다.",
      "hero.download": "Sherry 다운로드",
      "hero.source": "소스에서 실행",
      "stat.local": "로컬 우선",
      "stat.langs": "지원 UI 언어",
      "stat.license": "라이선스",
      "mock.online": "로컬 백엔드",
      "mock.chat": "대화",
      "mock.memory": "기억",
      "mock.tasks": "작업 목록",
      "mock.files": "파일",
      "mock.settings": "설정",
      "mock.persona": "타치바나 셰리",
      "mock.userMsg": "이 저장소를 요약하고 README에 짧은 섹션을 추가해 줄래?",
      "mock.memoryChip": "기억 2개 불러옴",
      "mock.agentMsg": "알겠어요~ 간결한 한국어 문서를 좋아하신다는 기억이 나요. 먼저 구조를 살펴보고 문단을 초안한 뒤 기존 스타일을 유지해 넣을게요.",
      "mock.taskTitle": "TaskFlow · 3단계",
      "mock.step1": "저장소 구조 확인",
      "mock.step2": "README 문단 작성",
      "mock.step3": "변경 적용 및 검증",
      "mock.placeholder": "Sherry에게 메시지 보내기…",
      "mock.workbench": "작업 공간",
      "mock.graph": "지식 그래프",
      "mock.terminal": "터미널 · 샌드박스",
      "mock.floatA": "계층형 장기 기억",
      "mock.floatASub": "중요한 것은 잊지 않습니다",
      "mock.floatB": "샌드박스 & 사람 개입",
      "mock.floatBSub": "항상 당신이 결정합니다",
      "features.kicker": "무엇을 할 수 있나요",
      "features.title": "성격도, 손도 가진 동료",
      "features.sub": "모든 것이 로컬에서 실행됩니다. 캐릭터를 유지하고 맥락을 기억하며, 필요할 때 실제로 행동에 나섭니다.",
      "f1.t": "캐릭터 그대로의 대화",
      "f1.d": "말투, 습관, 경계, 배경 이야기가 긴 연속 대화 내내 일관되게 유지됩니다.",
      "f2.t": "장기 기억",
      "f2.d": "당신과 프로젝트를 기억하고, 필요할 때 불러오며, 재시작 후에도 맥락을 이어갑니다.",
      "f3.t": "함께 자라는 스킬",
      "f3.d": "코딩, 리서치, 문서, 미디어, 일정 관리 내장 스킬은 물론 스스로 익힌 스킬까지 활용합니다.",
      "f4.t": "실제 작업 위임",
      "f4.d": "눈에 보이는 작업 목록을 세우고 단계를 나누며, 필요하면 서브에이전트를 병렬로 실행합니다.",
      "f5.t": "데스크톱 네이티브",
      "f5.d": "프로젝트 파일 읽기·수정, 웹 탐색, 터미널 명령, Git 확인, 화이트보드 스케치까지 한 창에서.",
      "f6.t": "멀티모달",
      "f6.d": "이미지, 오디오, 영상, 문서를 보내면 이해하고 전사하며 미디어도 생성합니다.",
      "f7.t": "먼저 챙기는 후속 작업",
      "f7.d": "예약 작업과 하트비트 검사로, 따로 재촉하지 않아도 장기 작업을 이어갑니다.",
      "f8.t": "채널과 자율성",
      "f8.d": "데스크톱 앱을 중심으로 QQ 채널 어댑터와 재사용 가능한 스킬 체계를 제공합니다.",
      "arch.kicker": "기술의 내면",
      "arch.title": "데모가 아니라 깊이를 위해",
      "arch.sub": "그래프 메모리, 오케스트레이션 에이전트, OS 수준 샌드박스를 결합한 로컬 우선 구조입니다.",
      "arch.n1t": "데스크톱 / QQ",
      "arch.n1d": "Nuxt 4 · Tauri 2",
      "arch.n2t": "TaskFlow",
      "arch.n2d": "계획 & 서브에이전트",
      "arch.n3t": "메모리 엔진",
      "arch.n3d": "그래프 · 의미 검색",
      "arch.n4t": "샌드박스",
      "arch.n4d": "도구 · 승인 게이트",
      "quick.kicker": "몇 분 만에 시작",
      "quick.title": "Sherry를 나답게 만들기",
      "quick.sub": "릴리즈를 설치하거나 소스에서 바로 실행하세요.",
      "quick.tabDesktop": "데스크톱 앱",
      "quick.tabSource": "소스에서 실행",
      "quick.d1": "GitHub Releases에서 Windows, macOS, Linux용 최신 설치 파일을 받으세요.",
      "quick.d2": "페르소나 프리셋을 고르거나 기본 Sherry(橘雪莉)을 그대로 사용하세요.",
      "quick.d3": "<strong>설정 → 모델 구성</strong>에서 제공자, 모델명, API 키와 최소 <strong>200,000 토큰</strong>의 컨텍스트 윈도우를 입력하세요.",
      "quick.d4": "대화를 시작하세요. 웹 검색(Tavily / SearXNG)과 로컬 모델은 선택 사항입니다.",
      "quick.releases": "릴리즈 보기 →",
      "quick.copy": "복사",
      "priv.kicker": "데이터는 당신의 것",
      "priv.title": "설계부터 로컬",
      "priv.text": "대화, 기억, 익힌 스킬, 로그, 설정은 설치 폴더가 아닌 OS 앱 데이터 디렉터리에 저장됩니다. Sherry 계정이나 필수 클라우드 서비스는 없으며, API 키는 직접 설정한 제공자에게만 전송됩니다.",
      "cta.title": "Sherry를 만나볼 준비가 되셨나요?",
      "cta.sub": "저장소에 Star를 누르거나 문서를 살펴보고, 곧바로 소스를 읽어보세요.",
      "cta.wiki": "Wiki ↗",
      "footer.made": "긴 대화와 실제 작업을 위해 만들어졌습니다.",
      copied: "복사됨 ✓"
    },
    ja: {
      label: "日本語",
      htmlLang: "ja",
      title: "Sherry（橘雪莉）・記憶し、実際に仕事をこなす AI パートナー",
      "meta.description": "Sherry（橘雪莉）は一貫したペルソナ、階層型長期記憶、再利用可能なスキル、サブエージェント、ローカルデスクトップアプリを備えたオープンソースのロールプレイ AI パートナーです。",
      "nav.features": "機能",
      "nav.architecture": "アーキテクチャ",
      "nav.quickstart": "クイックスタート",
      "nav.privacy": "プライバシー",
      "hero.badge": "オープンソース · MIT · ローカルで動作",
      "hero.title": "ただのチャットボットじゃない。<br /><em>仕事をこなす相棒。</em>",
      "hero.lead": "Sherry（橘雪莉）は一貫したペルソナを保ち、セッションを越えて大切な記憶を受け継ぎます。ローカルデスクトップアプリひとつで、ファイル・ブラウザ・ターミナルまで直接操作できます。",
      "hero.download": "Sherry をダウンロード",
      "hero.source": "ソースから起動",
      "stat.local": "ローカルファースト",
      "stat.langs": "対応 UI 言語",
      "stat.license": "ライセンス",
      "mock.online": "ローカルバックエンド",
      "mock.chat": "会話",
      "mock.memory": "記憶",
      "mock.tasks": "タスク一覧",
      "mock.files": "ファイル",
      "mock.settings": "設定",
      "mock.persona": "橘 雪莉",
      "mock.userMsg": "このリポジトリを要約して、README に短い節を追加してくれる？",
      "mock.memoryChip": "記憶を 2 件回想",
      "mock.agentMsg": "承知しました〜簡潔な日本語ドキュメントがお好みだったと覚えています。構成を確認して草案を作り、既存のスタイルを保ったまま追記しますね。",
      "mock.taskTitle": "TaskFlow · 3 ステップ",
      "mock.step1": "リポジトリ構成を確認",
      "mock.step2": "README の節を執筆",
      "mock.step3": "変更を適用して検証",
      "mock.placeholder": "Sherry にメッセージを送る…",
      "mock.workbench": "ワークベンチ",
      "mock.graph": "ナレッジグラフ",
      "mock.terminal": "ターミナル · サンドボックス",
      "mock.floatA": "階層型長期記憶",
      "mock.floatASub": "大切なことを忘れません",
      "mock.floatB": "サンドボックス & 人間確認",
      "mock.floatBSub": "常にあなたが主導権を持ちます",
      "features.kicker": "できること",
      "features.title": "個性と手を備えたパートナー",
      "features.sub": "すべてローカルで動作します。キャラクターを保ち、文脈を記憶し、必要なときに実際に行動します。",
      "f1.t": "キャラクターを貫く会話",
      "f1.d": "口調・癖・境界・背景設定が、長く続く対話でも一貫して保たれます。",
      "f2.t": "長期記憶",
      "f2.d": "あなたとプロジェクトのことを覚え、必要時に呼び出し、再起動後も文脈を引き継ぎます。",
      "f3.t": "育つスキル",
      "f3.d": "コーディング・調査・ドキュメント・メディア・スケジュールの組み込みスキルに加え、自ら学んだスキルも使います。",
      "f4.t": "実務を任せる",
      "f4.d": "見えるタスク計画を立てて手順を分割し、必要に応じてサブエージェントを並列実行します。",
      "f5.t": "デスクトップネイティブ",
      "f5.d": "プロジェクトファイルの読み書き、Web 閲覧、ターミナル実行、Git 確認、ホワイトボード描画まで同一ウィンドウで。",
      "f6.t": "マルチモーダル",
      "f6.d": "画像・音声・動画・書類を送れば理解・文字起こしを行い、メディア生成にも対応します。",
      "f7.t": "自発的なフォローアップ",
      "f7.d": "スケジュールジョブとハートビート検査により、促さなくても長期の作業を追跡します。",
      "f8.t": "チャネルと自律性",
      "f8.d": "デスクトップアプリを主拠点に、QQ チャネルアダプターと再利用可能なスキル体系を備えます。",
      "arch.kicker": "技術の中身",
      "arch.title": "デモではなく、実用のために",
      "arch.sub": "グラフ記憶・オーケストレーション・OS レベルサンドボックスを組み合わせたローカルファースト設計です。",
      "arch.n1t": "デスクトップ / QQ",
      "arch.n1d": "Nuxt 4 · Tauri 2",
      "arch.n2t": "TaskFlow",
      "arch.n2d": "計画 & サブエージェント",
      "arch.n3t": "記憶エンジン",
      "arch.n3d": "グラフ · 意味検索",
      "arch.n4t": "サンドボックス",
      "arch.n4d": "ツール · 承認ゲート",
      "quick.kicker": "数分で始められます",
      "quick.title": "Sherry を自分だけの相棒に",
      "quick.sub": "リリースを導入するか、ソースからそのまま起動できます。",
      "quick.tabDesktop": "デスクトップアプリ",
      "quick.tabSource": "ソースから起動",
      "quick.d1": "GitHub Releases から Windows / macOS / Linux 用の最新インストーラーをダウンロードします。",
      "quick.d2": "ペルソナのプリセットを選ぶか、既定の Sherry（橘雪莉）のまま使い始めます。",
      "quick.d3": "<strong>設定 → モデル構成</strong>を開き、プロバイダー・モデル名・API キーと、少なくとも <strong>200,000 トークン</strong>のコンテキストウィンドウを入力します。",
      "quick.d4": "会話を始めましょう。Web 検索（Tavily / SearXNG）とローカルモデルは任意です。",
      "quick.releases": "リリースを見る →",
      "quick.copy": "コピー",
      "priv.kicker": "データはあなたのもの",
      "priv.title": "設計からローカル",
      "priv.text": "会話・記憶・学習したスキル・ログ・設定はインストールフォルダではなく OS のアプリデータディレクトリに保存されます。Sherry アカウントや必須クラウドサービスはなく、API キーは設定したプロバイダーにのみ送信されます。",
      "cta.title": "Sherry に会ってみませんか？",
      "cta.sub": "リポジトリに Star を付けたり、ドキュメントを読んだり、ソースを直接眺めてみてください。",
      "cta.wiki": "Wiki ↗",
      "footer.made": "長い対話と、本当の仕事のために。",
      copied: "コピー済み ✓"
    }
  };

  const LANGS = ["en", "zh", "ko", "ja"];
  const STORAGE_KEY = "sherry-pages-lang";

  function detectLang() {
    const params = new URLSearchParams(window.location.search);
    const fromUrl = (params.get("lang") || "").toLowerCase();
    if (LANGS.includes(fromUrl)) return fromUrl;
    const saved = localStorage.getItem(STORAGE_KEY);
    if (LANGS.includes(saved)) return saved;
    const browser = (navigator.language || "").toLowerCase();
    const prefix = browser.split("-")[0];
    if (LANGS.includes(prefix)) return prefix;
    return "en";
  }

  let lang = detectLang();

  function applyLang(next) {
    if (!I18N[next]) next = "en";
    lang = next;
    localStorage.setItem(STORAGE_KEY, lang);
    const dict = I18N[lang];
    document.documentElement.lang = dict.htmlLang;
    document.title = dict.title;
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      const key = el.getAttribute("data-i18n");
      const value = dict[key];
      if (value === undefined) return;
      if (key === "hero.title" || key === "quick.d3") el.innerHTML = value;
      else el.textContent = value;
    });
    const meta = document.querySelector('[data-i18n-meta="description"]');
    if (meta && dict["meta.description"]) meta.setAttribute("content", dict["meta.description"]);
    const current = document.getElementById("langCurrent");
    if (current) current.textContent = dict.label;
    document.querySelectorAll("#langMenu [data-lang]").forEach((btn) => {
      const active = btn.dataset.lang === lang;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("sherry-pages-theme", theme);
  }

  const savedTheme = localStorage.getItem("sherry-pages-theme");
  if (savedTheme === "light" || savedTheme === "dark") applyTheme(savedTheme);
  else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) applyTheme("light");

  applyLang(lang);

  // Language picker
  const picker = document.getElementById("langPicker");
  const langToggle = document.getElementById("langToggle");
  function closePicker() {
    picker?.classList.remove("open");
    langToggle?.setAttribute("aria-expanded", "false");
  }
  langToggle?.addEventListener("click", (e) => {
    e.stopPropagation();
    const open = picker.classList.toggle("open");
    langToggle.setAttribute("aria-expanded", open ? "true" : "false");
  });
  document.querySelectorAll("#langMenu [data-lang]").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyLang(btn.dataset.lang);
      closePicker();
    });
  });
  document.addEventListener("click", (e) => {
    if (picker && !picker.contains(e.target)) closePicker();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closePicker();
  });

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
        const original = I18N[lang]["quick.copy"];
        btn.textContent = I18N[lang].copied;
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
