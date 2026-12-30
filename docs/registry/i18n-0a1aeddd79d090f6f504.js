/* dsh-xray i18n — zero-build, shared across index, registry, levels, and docs */
window.XRAY_I18N = {
en: {
  _name: 'EN',
  'nav.home': 'Check',
  'nav.registry': 'All plugins',
  'nav.levels': 'Levels',
  'nav.report': 'Report',
  'nav.guide': 'How it works',
  'nav.changelog': 'Changelog',
  'nav.github': 'GitHub',

  'hero.pageTitle': 'dsh-xray — Check what a DeepSeek Harness plugin can touch',
  'hero.title': 'Before you install a plugin,<br>see what it can touch',
  'hero.sub': 'Enter a plugin name to see in 3 seconds whether it patches the runtime, runs commands, or reads credentials.',
  'hero.searchPh': 'Search a plugin name, e.g. dsh-pet or distilly',
  'hero.searchBtn': 'Check',
  'hero.try': 'Try:',
  'hero.tabPopular': 'Featured',
  'hero.tabLow': 'Low permission',
  'hero.tabHigh': 'High permission',
  'hero.stat': (s) => `${s.scanned.toLocaleString()} plugins scanned · refreshed daily`,
  'hero.statError': 'Statistics unavailable.',
  'hero.browseAll': (n) => `Browse all ${n.toLocaleString()} plugins →`,
  'hero.searchMore': (n) => `See all ${n.toLocaleString()} matches in full list →`,

  'tier.ok': 'Low',
  'tier.warn': 'Notice',
  'tier.high': 'High',
  'tier.unk': 'Unscanned',
  'tier.none': 'No sensitive behavior',
  'tier.view': 'Details →',
  'tier.close': 'Close',

  'plain.runtime_patch': 'Patches core runtime',
  'plain.prompt_surface': 'Edits system prompt',
  'plain.api_intercept': 'Intercepts API traffic',
  'plain.subprocess_service': 'Spawns subprocesses',
  'plain.tool_gate': 'Controls tool execution',
  'plain.exec': 'Runs system commands',
  'plain.eval': 'Runs dynamic code',
  'plain.base64_decode': 'Decodes hidden payloads',
  'plain.net_server': 'Opens local server',
  'plain.token_env': 'Reads credentials',
  'plain.install_script': 'Runs install script',
  'plain.no_manifest': 'Missing manifest',
  'plain.exec_bundled': 'Runs commands (build output)',
  'plain.eval_bundled': 'Dynamic code (build output)',
  'plain.base64_decode_bundled': 'Base64 decode (build output)',
  'plain.net_server_bundled': 'Local server (build output)',
  'plain.exec_tooling': 'Dev script commands',
  'plain.eval_tooling': 'Dev script eval',
  'plain.base64_decode_tooling': 'Dev script base64',
  'plain.net_server_tooling': 'Dev script server',
  'plain.token_env_tooling': 'Dev script credentials',
  'plain.exec_ref': 'Mentions child_process',
  'plain.dev_surface': 'Test/example code only',
  'plain.dev_manifest': 'Test fixture manifest only',

  'plainDesc.runtime_patch': 'Modifies DeepSeek Harness runtime files when loaded.',
  'plainDesc.prompt_surface': 'Can alter system instructions sent to the model.',
  'plainDesc.api_intercept': 'Sits between you and the model API requests.',
  'plainDesc.subprocess_service': 'Can launch background commands or processes.',
  'plainDesc.tool_gate': 'Can intercept or gate other agent tools.',
  'plainDesc.exec': 'Executes shell or system commands from shipped code.',
  'plainDesc.eval': 'Executes dynamically generated code via eval / Function.',
  'plainDesc.base64_decode': 'Decodes base64 strings in shipped code.',
  'plainDesc.net_server': 'Starts a local HTTP or network listener.',
  'plainDesc.token_env': 'Reads API keys, tokens, or password-like env vars.',
  'plainDesc.install_script': 'Runs scripts automatically during installation.',
  'plainDesc.exec_bundled': 'Command execution appears inside bundled output files.',
  'plainDesc.eval_bundled': 'Dynamic eval appears inside bundled output files.',
  'plainDesc.net_server_bundled': 'Network server code appears inside bundled output.',
  'plainDesc.base64_decode_bundled': 'Base64 decoding appears inside bundled output.',
  'plainDesc.exec_tooling': 'Command execution only in unshipped dev/build scripts.',
  'plainDesc.token_env_tooling': 'Credential reads only in unshipped dev scripts.',

  'detail.whatTitle': 'What this plugin can do',
  'detail.noneBox': 'No sensitive behavior detected in shipped code — does not patch the runtime, run system commands, or read credentials.',
  'detail.evidenceTitle': 'Source code evidence (for engineers)',
  'detail.openCard': 'Standalone card',
  'detail.openGithub': 'GitHub',
  'detail.colCapability': 'Behavior',
  'detail.colFlag': 'Flag',
  'detail.colEvidence': 'File : Line',
  'detail.badgePrompt': 'Authors can embed this capability badge in README:',

  'reg.title': 'All plugins',
  'reg.search': 'Search plugin name, author, or description',
  'reg.all': 'All',
  'reg.low': 'Low permission',
  'reg.warn': 'Notice',
  'reg.high': 'High permission',
  'reg.pluginOnly': 'Installable only',
  'reg.stats': (s) => `<b>${s.scanned.toLocaleString()}</b> scanned out of ${s.discovered.toLocaleString()} repos · updated ${s.date} UTC`,
  'reg.type.client-only': 'Not installable · client-only manifest',
  'reg.type.skill': 'Skill package (not an installable plugin)',
  'reg.type.library': 'Library package (not a plugin)',
  'reg.type.code-only': 'Not installable · missing plugin manifest',
  'reg.type.unrelated': 'No dsh integration detected',
  'reg.empty': 'No matching plugins found.',
  'reg.loading': 'Loading…',
  'reg.unscanned': 'Pending scan',
  'reg.prev': 'Previous',
  'reg.next': 'Next',
  'reg.range': (first, last, total) => `${first}–${last} of ${total.toLocaleString()}`,
  'reg.indexLoading': 'Loading full search index…',
  'reg.indexProgress': (done, total) => `Loading index (${done}/${total})…`,
  'reg.indexError': 'Could not load the search index.',
  'reg.detailError': 'Could not load plugin details.',
  'reg.copyError': 'Copy failed — please select and copy.',
  'reg.retry': 'Retry',
  'reg.notFound': 'This repository is not in the current registry.',
  'reg.flags': 'Source evidence',
  'reg.services': 'Injected services',
  'reg.hooks': 'Hooks',
  'reg.domains': 'Outbound domains',
  'reg.env': 'Environment variables',
  'reg.tools': (n, f) => `${n} tool registration(s) · ${f} files scanned`,
  'reg.toolsPartial': (n) => `${n} confirmed registration(s); static analysis incomplete.`,
  'reg.deferred': 'Refresh pending; showing the latest completed scan.',
  'reg.toolEvidence': 'Tool registrations',
  'reg.copy': 'Copy badge',
  'reg.copied': 'Copied',

  'levels.title': 'How permission levels work',
  'lv.lede': 'Plain-language tiers summarize what a plugin can touch inside your agent — not whether it is malicious.',
  'lv.lowTitle': 'Low permission (C0 / C1)',
  'lv.lowBody': 'Does not patch the runtime, run shell commands, or read credentials. Only provides text, prompts, or ordinary tool calls.',
  'lv.warnTitle': 'Notice (C2)',
  'lv.warnBody': 'Touches one powerful surface — such as patching the runtime, executing commands, or reading credentials. Worth a quick glance before installing.',
  'lv.highTitle': 'High permission (C3)',
  'lv.highBody': 'Combines powerful capabilities with sensitive behavior (e.g. runtime patches plus credential access or shell commands). Legitimate for desktop shells or plugin managers — just know before installing.',
  'levels.note': 'Levels measure capability surface and transparency, not maliciousness. Click any plugin to verify the exact file and line on GitHub.',
  'lv.open': 'Open full interactive diagram →',
  'lv.diagram': 'Capability levels diagram',

  'faq.title': 'Common questions',
  'f1.q': 'Does "High permission" mean I should not install it?',
  'f1.a': 'No. Desktop apps, TUI tools, and plugin markets genuinely need broad permissions. High permission simply means you should know what it can touch before installing.',
  'f2.q': 'Do you execute plugin code or scan for malware?',
  'f2.a': 'Never. dsh-xray only performs static code analysis and reports exact file:line facts. It measures capability surface, not author intent.',
  'f3.q': 'How do authors add a badge or report a false positive?',
  'f3.a': 'Click any plugin row and hit "Copy badge" for your README. If a finding looks wrong, open an issue with the cited file:line — rules are fixed publicly and picked up on the next daily scan.',

  'foot.oss': 'Apache-2.0 · static analysis only · false positives:',
  'foot.issue': 'open an issue',
  'foot.collections': 'Browse by capability',
},

zh: {
  _name: '中文',
  'nav.home': '查插件',
  'nav.registry': '全部插件',
  'nav.levels': '怎么看懂分级',
  'nav.report': '生态报告',
  'nav.guide': '插件机制',
  'nav.changelog': '更新日志',
  'nav.github': 'GitHub',

  'hero.pageTitle': 'dsh-xray · 装插件之前，先看它会动你什么',
  'hero.title': '装插件之前，<br>先看它会动你什么',
  'hero.sub': '输入名字，3 秒看清它会不会改主程序、跑命令或读密钥。',
  'hero.searchPh': '搜插件名，比如 dsh-pet 或 distilly',
  'hero.searchBtn': '查一下',
  'hero.try': '试试看：',
  'hero.tabPopular': '热门插件',
  'hero.tabLow': '低权限 · 放心装',
  'hero.tabHigh': '有高权限',
  'hero.stat': (s) => `已收录 ${s.scanned.toLocaleString()} 个插件 · 每日更新`,
  'hero.statError': '统计暂不可用。',
  'hero.browseAll': (n) => `浏览全部 ${n.toLocaleString()} 个插件 →`,
  'hero.searchMore': (n) => `在完整列表中查看全部 ${n.toLocaleString()} 条匹配 →`,

  'tier.ok': '低权限',
  'tier.warn': '留意',
  'tier.high': '高权限',
  'tier.unk': '待扫描',
  'tier.none': '未发现敏感行为',
  'tier.view': '看详情 →',
  'tier.close': '收起',

  'plain.runtime_patch': '改主程序',
  'plain.prompt_surface': '改提示词',
  'plain.api_intercept': '拦接口',
  'plain.subprocess_service': '起子进程',
  'plain.tool_gate': '管控工具',
  'plain.exec': '跑命令',
  'plain.eval': '动态执行代码',
  'plain.base64_decode': '解码隐藏内容',
  'plain.net_server': '开本地服务',
  'plain.token_env': '读密钥',
  'plain.install_script': '安装时跑脚本',
  'plain.no_manifest': '缺少清单',
  'plain.exec_bundled': '构建产物含命令',
  'plain.eval_bundled': '构建产物含 eval',
  'plain.base64_decode_bundled': '构建产物含解码',
  'plain.net_server_bundled': '构建产物含服务',
  'plain.exec_tooling': '开发脚本跑命令',
  'plain.eval_tooling': '开发脚本 eval',
  'plain.base64_decode_tooling': '开发脚本解码',
  'plain.net_server_tooling': '开发脚本起服务',
  'plain.token_env_tooling': '开发脚本读凭证',
  'plain.exec_ref': '仅提及命令接口',
  'plain.dev_surface': '仅测试代码涉及',
  'plain.dev_manifest': '仅测试夹具清单',

  'plainDesc.runtime_patch': '会向 DeepSeek Harness 主程序打补丁，影响核心行为。',
  'plainDesc.prompt_surface': '可以修改发给模型的系统提示词。',
  'plainDesc.api_intercept': '可以介入你和模型之间的接口请求。',
  'plainDesc.subprocess_service': '可以启动后台子进程或外部程序。',
  'plainDesc.tool_gate': '可以拦截或接管其他工具的调用。',
  'plainDesc.exec': '发布代码中包含执行系统命令的调用。',
  'plainDesc.eval': '通过 eval / Function 动态执行代码。',
  'plainDesc.base64_decode': '在发布代码中解码 base64 内容。',
  'plainDesc.net_server': '会监听本地网络端口或起服务。',
  'plainDesc.token_env': '会读取含 KEY、TOKEN、SECRET 等名称的环境变量或凭证。',
  'plainDesc.install_script': '安装插件时会自动执行脚本。',
  'plainDesc.exec_bundled': '打包后的构建产物中包含系统命令执行。',
  'plainDesc.eval_bundled': '打包后的构建产物中包含动态执行代码。',
  'plainDesc.net_server_bundled': '构建产物中包含本地网络服务代码。',
  'plainDesc.base64_decode_bundled': '构建产物中包含 base64 解码逻辑。',
  'plainDesc.exec_tooling': '仅在不随包发布的开发构建脚本中出现，不影响安装运行。',
  'plainDesc.token_env_tooling': '仅在不随包发布的开发脚本中读取凭证。',

  'detail.whatTitle': '装了这个插件，它能做什么',
  'detail.noneBox': '未发现敏感行为 —— 不改主程序、不执行系统命令，也不读取账号密钥。',
  'detail.evidenceTitle': '源码依据（工程师核验用）',
  'detail.openCard': '独立详情页',
  'detail.openGithub': 'GitHub 源码',
  'detail.colCapability': '行为说明',
  'detail.colFlag': '标志',
  'detail.colEvidence': '文件与行号',
  'detail.badgePrompt': '作者可以把安全检查徽章贴到 README：',

  'reg.title': '全部插件',
  'reg.search': '搜插件名、作者或简介',
  'reg.all': '全部',
  'reg.low': '低权限',
  'reg.warn': '需留意',
  'reg.high': '高权限',
  'reg.pluginOnly': '只看可安装',
  'reg.stats': (s) => `共发现 ${s.discovered.toLocaleString()} 个仓库，已扫描 <b>${s.scanned.toLocaleString()}</b> 个 · 更新于 ${s.date} UTC`,
  'reg.type.client-only': '暂不可直接安装 · 仅声明客户端',
  'reg.type.skill': '属于 Skill，非可安装插件',
  'reg.type.library': '属于依赖库，非插件',
  'reg.type.code-only': '暂不可直接安装 · 缺少插件清单',
  'reg.type.unrelated': '未发现 dsh 接入代码',
  'reg.empty': '没有找到匹配的插件。',
  'reg.loading': '加载中…',
  'reg.unscanned': '等待扫描',
  'reg.prev': '上一页',
  'reg.next': '下一页',
  'reg.range': (first, last, total) => `第 ${first}–${last} 条，共 ${total.toLocaleString()} 条`,
  'reg.indexLoading': '正在加载全量索引…',
  'reg.indexProgress': (done, total) => `正在加载索引（${done}/${total}）…`,
  'reg.indexError': '索引加载失败，请重试。',
  'reg.detailError': '插件详情加载失败。',
  'reg.copyError': '复制失败，请手动选中复制。',
  'reg.retry': '重试',
  'reg.notFound': '当前列表中没有找到这个仓库。',
  'reg.flags': '源码依据',
  'reg.services': '调用的系统服务',
  'reg.hooks': '监听的钩子',
  'reg.domains': '访问的外联域名',
  'reg.env': '读取的环境变量',
  'reg.tools': (n, f) => `工具注册 ${n} 处 · 已扫描 ${f} 个代码文件`,
  'reg.toolsPartial': (n) => `已确认 ${n} 处工具注册（静态分析未完全覆盖）。`,
  'reg.deferred': '等待本轮刷新，当前展示上一次扫描结果。',
  'reg.toolEvidence': '工具注册位置',
  'reg.copy': '复制徽章代码',
  'reg.copied': '已复制',

  'levels.title': '怎么看懂权限分级',
  'lv.lede': '我们把代码能触碰的能力面浓缩成三档人话信号，帮你装前心里有数；权限高不等于有恶意。',
  'lv.lowTitle': '低权限 · 放心装（C0 / C1）',
  'lv.lowBody': '不改主程序、不跑系统命令、不读账号密钥，通常只是文本技巧、常规工具或普通联网功能。',
  'lv.warnTitle': '需留意（C2）',
  'lv.warnBody': '涉及一项较强的权限（如改主程序、跑命令或读密钥），建议装前点开看一眼是否符合它的功能预期。',
  'lv.highTitle': '高权限（C3）',
  'lv.highBody': '同时具备多项强能力与敏感行为。像桌面客户端、插件市场这类工具确实需要高权限，知情后再装即可。',
  'levels.note': '分级只说明插件能做什么，不代表恶意判定。每条结论都能展开到 GitHub 具体代码行核对。',
  'lv.open': '打开完整交互图解 →',
  'lv.diagram': '权限分级示意图',

  'faq.title': '常见疑问',
  'f1.q': '标了「高权限」是不是就不能装？',
  'f1.a': '不是。像桌面外壳、插件市场这类正当工具确实需要高权限。标出来只是为了让你在装之前心里有数，而不是一刀切拒绝。',
  'f2.q': '你们会运行插件代码吗？能查出病毒吗？',
  'f2.a': '绝不运行任何代码。dsh-xray 只做静态代码扫描，如实列出插件能碰什么并附上源码行号，不替代杀毒或意图判断。',
  'f3.q': '作者怎么挂徽章，或者反馈误报？',
  'f3.a': '点开任意插件详情即可一键复制 README 徽章。如果某条源码判断有误，直接提 issue 即可，规则公开修复后次日扫描生效。',

  'foot.oss': 'Apache-2.0 · 仅静态分析不运行代码 · 误报请',
  'foot.issue': '提 issue',
  'foot.collections': '按能力专题浏览',
},

ja: {
  _name: 'JA',
  'nav.home': 'チェック',
  'nav.registry': '一覧',
  'nav.levels': 'レベル説明',
  'nav.report': 'レポート',
  'nav.guide': '仕組み',
  'nav.changelog': '更新履歴',
  'nav.github': 'GitHub',

  'hero.pageTitle': 'dsh-xray · プラグインを入れる前に、何に触れるか確認する',
  'hero.title': 'プラグインを入れる前に、<br>何に触れるか確認する',
  'hero.sub': '名前を入れるだけで、本体改変・コマンド実行・認証情報読み取りの有無を 3 秒で確認できます。',
  'hero.searchPh': 'プラグイン名で検索（例：dsh-pet、distilly）',
  'hero.searchBtn': '調べる',
  'hero.try': '例：',
  'hero.tabPopular': '注目',
  'hero.tabLow': '低権限',
  'hero.tabHigh': '高権限',
  'hero.stat': (s) => `${s.scanned.toLocaleString()} 件を解析済み · 毎日更新`,
  'hero.statError': '統計を取得できませんでした。',
  'hero.browseAll': (n) => `全 ${n.toLocaleString()} 件のプラグインを見る →`,
  'hero.searchMore': (n) => `一覧ページで全 ${n.toLocaleString()} 件を見る →`,

  'tier.ok': '低権限',
  'tier.warn': '要注意',
  'tier.high': '高権限',
  'tier.unk': '未解析',
  'tier.none': '機微な動作なし',
  'tier.view': '詳細 →',
  'tier.close': '閉じる',

  'plain.runtime_patch': '本体を改変',
  'plain.prompt_surface': 'プロンプト改変',
  'plain.api_intercept': 'API 傍受',
  'plain.subprocess_service': '子プロセス起動',
  'plain.tool_gate': 'ツール制御',
  'plain.exec': 'コマンド実行',
  'plain.eval': '動的コード実行',
  'plain.base64_decode': 'Base64 復号',
  'plain.net_server': 'ローカルサーバ起動',
  'plain.token_env': '認証情報読取',
  'plain.install_script': '導入時スクリプト',
  'plain.no_manifest': 'マニフェスト無し',
  'plain.exec_bundled': 'コマンド実行',
  'plain.eval_bundled': '動的コード実行',
  'plain.base64_decode_bundled': 'Base64 復号',
  'plain.net_server_bundled': 'ローカルサーバ',
  'plain.exec_tooling': '開発スクリプト実行',
  'plain.eval_tooling': '開発スクリプト eval',
  'plain.base64_decode_tooling': '開発スクリプト復号',
  'plain.net_server_tooling': '開発スクリプトサーバ',
  'plain.token_env_tooling': '開発スクリプト認証',
  'plain.exec_ref': 'child_process 言及のみ',
  'plain.dev_surface': 'テストコードのみ',
  'plain.dev_manifest': 'テスト用マニフェスト',

  'detail.whatTitle': 'このプラグインができること',
  'detail.noneBox': '出荷コードに機微な権限は見つかりませんでした（本体改変・コマンド実行・認証読取なし）。',
  'detail.evidenceTitle': 'ソースコード根拠（開発者向け）',
  'detail.openCard': '詳細ページ',
  'detail.openGithub': 'GitHub',
  'detail.colCapability': '動作',
  'detail.colFlag': 'フラグ',
  'detail.colEvidence': 'ファイル・行番号',
  'detail.badgePrompt': 'README 用バッジ：',

  'reg.title': '全プラグイン一覧',
  'reg.search': '名前・作者・説明で検索',
  'reg.all': 'すべて',
  'reg.low': '低権限',
  'reg.warn': '要注意',
  'reg.high': '高権限',
  'reg.pluginOnly': '導入可能のみ',
  'reg.stats': (s) => `${s.discovered.toLocaleString()} 件中 <b>${s.scanned.toLocaleString()}</b> 件を解析済み · 更新 ${s.date} UTC`,
  'reg.type.client-only': '導入不可 · クライアント宣言のみ',
  'reg.type.skill': 'スキル（プラグイン本体ではない）',
  'reg.type.library': 'ライブラリ（プラグインではない）',
  'reg.type.code-only': '導入不可 · マニフェスト無し',
  'reg.type.unrelated': 'dsh 連携なし',
  'reg.empty': '一致するプラグインがありません。',
  'reg.loading': '読み込み中…',
  'reg.unscanned': '未解析',
  'reg.prev': '前へ',
  'reg.next': '次へ',
  'reg.range': (first, last, total) => `${total.toLocaleString()} 件中 ${first}–${last} 件`,
  'reg.indexLoading': '検索インデックスを読み込み中…',
  'reg.indexProgress': (done, total) => `インデックス読込中 (${done}/${total})…`,
  'reg.indexError': 'インデックスを読み込めませんでした。',
  'reg.detailError': '詳細を読み込めませんでした。',
  'reg.copyError': 'コピーに失敗しました。',
  'reg.retry': '再試行',
  'reg.notFound': '対象リポジトリが見つかりません。',
  'reg.flags': '根拠',
  'reg.services': '注入サービス',
  'reg.hooks': 'フック',
  'reg.domains': '外部ドメイン',
  'reg.env': '環境変数',
  'reg.tools': (n, f) => `ツール登録 ${n} 箇所 · ${f} ファイル解析`,
  'reg.toolsPartial': (n) => `確認済み登録 ${n} 件（解析一部未完了）`,
  'reg.deferred': '更新待ち（前回結果を表示中）',
  'reg.toolEvidence': 'ツール登録箇所',
  'reg.copy': 'バッジをコピー',
  'reg.copied': 'コピー済み',

  'levels.title': '権限レベルの見方',
  'lv.lede': '悪意の判定ではなく、プラグインが触れる範囲を 3 段階で分かりやすく示します。',
  'lv.lowTitle': '低権限（C0 / C1）',
  'lv.lowBody': '本体改変・コマンド実行・認証読取を含まず、通常のツールやテキスト処理のみを行います。',
  'lv.warnTitle': '要注意（C2）',
  'lv.warnBody': '本体改変やコマンド実行など強い権限を 1 つ含みます。導入前に用途と合うか確認してください。',
  'lv.highTitle': '高権限（C3）',
  'lv.highBody': '強い権限と機微な挙動を併せ持ちます。デスクトップ統合など正当な理由で必要な場合もあります。',
  'levels.note': 'レベルは能力面の広さを示すもので、悪意の有無ではありません。',
  'lv.open': 'インタラクティブ図を開く →',
  'lv.diagram': '権限レベル図',

  'faq.title': 'よくある質問',
  'f1.q': '「高権限」だと入れない方がいいですか？',
  'f1.a': 'いいえ。デスクトップ統合やマーケット機能などは正当に広い権限を必要とします。知った上で判断するための表示です。',
  'f2.q': 'コードを実行したりウイルス検査をしていますか？',
  'f2.a': '実行しません。静的解析でソースの該当行を示すだけであり、意図や悪意の判定は行いません。',
  'f3.q': 'バッジ掲載や誤検知の報告は？',
  'f3.a': '各プラグインの詳細からバッジをコピーできます。誤検知は該当行を添えて Issue でお知らせください。',

  'foot.oss': 'Apache-2.0 · 静的解析のみ · 誤検知は',
  'foot.issue': 'Issue へ',
  'foot.collections': '能力別に探す',
},
};

window.xray = (function () {
  const langs = Object.keys(XRAY_I18N);
  const q = new URLSearchParams(location.search).get('lang');
  const saved = localStorage.getItem('xray-lang');
  const nav = (navigator.language || 'en').toLowerCase();
  let lang = q || saved || (nav.startsWith('zh') ? 'zh' : nav.startsWith('ja') ? 'ja' : 'en');
  if (!langs.includes(lang)) lang = 'en';

  const t = (key, ...args) => {
    const v = XRAY_I18N[lang][key] ?? XRAY_I18N.en[key] ?? key;
    return typeof v === 'function' ? v(...args) : v;
  };

  const FLAG_PRIORITY = [
    'runtime_patch', 'token_env', 'prompt_surface', 'api_intercept',
    'install_script', 'exec', 'subprocess_service', 'eval',
    'net_server', 'tool_gate', 'exec_bundled', 'eval_bundled',
    'net_server_bundled', 'base64_decode', 'base64_decode_bundled',
  ];

  function tierInfo(level) {
    if (level < 0) return { key: 'unk', cls: 'unk', badge: 'tier-unk', label: t('tier.unk') };
    if (level >= 3) return { key: 'high', cls: 'high', badge: 'tier-high', label: t('tier.high') };
    if (level === 2) return { key: 'warn', cls: 'warn', badge: 'tier-warn', label: t('tier.warn') };
    return { key: 'ok', cls: 'ok', badge: 'tier-ok', label: t('tier.ok') };
  }

  function summarizeFlags(flagIds) {
    const raw = (flagIds || []).map(f => (typeof f === 'string' ? f : f.id));
    if (!raw.length) return t('tier.none');
    const seen = new Set();
    const ordered = [
      ...FLAG_PRIORITY.filter(id => raw.includes(id)),
      ...raw.filter(id => !FLAG_PRIORITY.includes(id)),
    ];
    const labels = [];
    for (const id of ordered) {
      const label = t('plain.' + id);
      if (label && !seen.has(label)) {
        seen.add(label);
        labels.push(label);
      }
      if (labels.length >= 2) break;
    }
    return labels.length ? labels.join(' · ') : t('tier.none');
  }

  function formatStars(n) {
    const num = Number(n || 0);
    if (num >= 10000) return (num / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    if (num >= 1000) return (num / 1000).toFixed(1) + 'k';
    return String(num);
  }

  function applyStatic() {
    document.documentElement.lang = lang === 'zh' ? 'zh-CN' : lang;
    document.querySelectorAll('[data-i18n]').forEach(el => { el.innerHTML = t(el.dataset.i18n); });
    document.querySelectorAll('[data-i18n-ph]').forEach(el => { el.placeholder = t(el.dataset.i18nPh); });
  }

  function mountSwitcher(el) {
    if (!el) return;
    el.innerHTML = langs.map(l =>
      `<button type="button" class="lang-btn ${l === lang ? 'on' : ''}" data-lang="${l}">${XRAY_I18N[l]._name}</button>`).join('');
    el.addEventListener('click', e => {
      const btn = e.target.closest('[data-lang]');
      if (!btn) return;
      const l = btn.dataset.lang;
      if (!l || l === lang) return;
      localStorage.setItem('xray-lang', l);
      const url = new URL(location);
      url.searchParams.delete('lang');
      history.replaceState(null, '', url);
      location.reload();
    });
  }

  return { lang, t, tierInfo, summarizeFlags, formatStars, applyStatic, mountSwitcher };
})();
