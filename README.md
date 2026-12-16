# 文献下载自动化

把 DOI 或论文题名清单交给 Codex，逐篇取回可访问的全文。也可以直接运行 Python 命令。你可以先看哪些文献已到、哪些需要登录、哪些 PDF 的题名不符，再决定是否归档。

[下载技能 ZIP](https://github.com/ttacit666-eng/literature-download-automation/releases/latest/download/literature-download.zip) · [查看版本和校验值](https://github.com/ttacit666-eng/literature-download-automation/releases/latest) · [示例队列](literature-download/examples/queue.csv) · [技能说明](literature-download/SKILL.md)

| 你手上的材料 | 选择 | 得到什么 |
|---|---|---|
| 一串 DOI 或公开 PDF 直链 | `fetch --mode oa` | 从开放来源收取可核验的 PDF |
| 有机构订阅的文献 | `fetch --mode browser` | 用本人登录的专用 Edge 或 Chrome 点击匹配文章的 PDF 按钮 |
| 已手动下载的 PDF | `sync` | 用首页核对题名，预览新文件名与清单序号 |
| 刚升级的 Zotero | `zotero --check` | 检查桌面端版本、本地 API 和个人库顶层记录数 |
| 已归档的论文 | `zotero --match` | 查找 Zotero 个人库中的父条目，导出待导入题录和对照表 |

## 安装到 Codex

先下载上面的 ZIP，解压后保留整个 `literature-download` 文件夹。里面应直接包含 `SKILL.md`、`agents` 和 `scripts`。放入个人技能目录，例如 Windows 的 `%USERPROFILE%\.codex\skills\`。若设置了 `CODEX_HOME`，使用其下的 `skills`。重启 Codex 或开启能识别新技能的会话。已有同名技能时先另存旧版。

也可将下面的安装请求发给支持 GitHub 技能安装的 Codex。

> 请用 skill-installer 从 https://github.com/ttacit666-eng/literature-download-automation/tree/main/literature-download 安装技能。先检查脚本，用独立虚拟环境安装依赖。暂不启动浏览器或下载论文。

安装后可以直接这样提问。

> 用 $literature-download 检查我提供的 DOI 清单。先取公开全文，按编号列出已下载、已重复和缺全文的条目。给我归档预览，暂时不要移动文件。

> 用 $literature-download 处理这份订阅清单。我已经在专用窗口登录知网，只下载 B01、B03 两篇。遇到登录失效、验证或购买提示就停下该篇。把 PDF 存到我的收件目录。

## 在 Windows 上试跑

要求 Python 3.10 或更新版本。示例用 PowerShell，在解压出的 `literature-download` 文件夹内运行。使用 Git 克隆时，先进入仓库里的同名技能子目录。以下命令只用公开论文做示范，不需要 Zotero 或浏览器。

```powershell
py -3 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
$lib = Join-Path $HOME "LiteratureLibrary"
$cli = ".\scripts\literature.py"
& $py $cli --library $lib init
& $py $cli --library $lib check --list .\examples\queue.csv
& $py $cli --library $lib fetch --mode oa --list .\examples\queue.csv
& $py $cli --library $lib sync
```

确认文件名与题名后再归档。

```powershell
& $py $cli --library $lib sync --apply
& $py $cli --library $lib audit
```

`sync --apply` 会创建 `第一作者_年份_题名.pdf`，逐份核验 SHA-256，再登记到 `library.csv`。成功登记后移除收件目录中的对应文件。遇到同名文件、短文、标题冲突或占用中的清单，保留原件供核对。首次使用请选独立资料目录。程序不会识别其他工具的自定义台账。

## 换成自己的清单

`init` 会在资料目录中创建空的 `queue.csv`。填完它就可以省略 `--list`。额外的清单可使用 UTF-8 CSV，或每行一条 DOI 的 UTF-8 文本文件。

```csv
id,site,title,doi,url,author,year,sourcetitle,parent_key
A01,OA,Deep Residual Learning for Image Recognition,10.48550/arXiv.1512.03385,https://arxiv.org/pdf/1512.03385,He,2015,arXiv,
```

- `id` 是本批的唯一编号。用 `--ids A01 A03` 选择部分条目。没有编号时按行生成。
- `site` 可填知网、纬度学术资源在线、ScienceDirect 等。每次执行只选一个模式，混合队列请按编号分批。
- `title` 填原件题名。含逗号的字段要加双引号。知网、纬度学术按准确题名检索。没有 DOI 时也可用题名与详情页链接。
- `doi` 可填纯 DOI 或 doi.org 地址。开放模式用 Crossref 或 OpenAlex 补题录，按 DOI 查询 OpenAlex 的公开地址。只有设置了环境变量 `UNPAYWALL_EMAIL` 才会向 Unpaywall 提交该邮箱和 DOI 作为后备查询。
- `url` 在开放模式填公开 PDF 直链，包括 NASA NTRS、arXiv 和机构库。浏览器模式填可信文章详情页。没有合适直链时留空。不要填带签名、令牌或会话信息的链接。
- `author`、`year` 用于归档，填写第一作者和四位年份。`sourcetitle` 是出处，`parent_key` 可填已有 Zotero 父键。题录不完整时先补齐再执行 `sync`。中文表头也可用 `编号,站点,原题名,DOI,链接,第一作者,年份,出处,父键`。

**手动收件**　把 PDF 放在资料目录下的 `_待入库`，文件名可以不规范。用同一份含完整题名的 CSV 运行 `sync --list 文件名` 预览，确认后加 `--apply`。只有 DOI 的文本适合自动获取，手工收件需要 CSV 提供题名和命名字段。

## 订阅文献

1. 在上面的 PowerShell 会话中执行 `& $py -m pip install -r requirements-browser.txt`。脚本使用电脑已有的浏览器。
2. 本人双击 `scripts\启动下载专用浏览器.cmd`，在专用窗口登录有访问权限的平台。默认打开知网、纬度学术资源在线、ScienceDirect。启动器优先使用 Edge，其次 Chrome。
3. 审核队列中的网站和编号，保持窗口打开。下例假定资料库的 `queue.csv` 已经填写 B01 与 B03。

```powershell
& $py $cli --library $lib check --ids B01 B03
& $py $cli --library $lib fetch --mode browser --ids B01 B03 --interactive
& $py $cli --library $lib sync
```

专用配置放在 `%LOCALAPPDATA%\LiteratureDownload\browser_profile`。调试端口只监听本机 `127.0.0.1:9333`。本机其他程序在端口开放期间也可能控制该窗口，请只在可信电脑上使用，任务结束后关闭整个专用窗口。不要在任务期间用该窗口处理其他事务。该工具没有读取浏览器配置文件、导出 Cookie 或截图的步骤。

只下载你有权取得的论文。执行前确认站点允许相应使用。脚本在两篇尝试之间随机等待 8–15 秒，同一订阅站点连续最多处理 10 篇。开放模式同一篇最多尝试 3 个候选 PDF 地址，间隔至少 5 秒。遇付费、权限限制、验证码或滑块时跳过或等待本人处理。`--interactive` 仅用于可交互终端。网站改版、内嵌阅读器、跨站验证等情况可能需要本人手动保存 PDF。没有自动购买、绕过验证或获取 CAJ 的功能。

## Zotero 10 和旧版资料库

**首次使用或升级后，先检查连接。** 打开 Zotero，等资料库加载完毕。在“设置 → 高级”勾选允许本机其他应用与 Zotero 通信。检查命令只读本机接口的响应头，无需准备文献清单。

```powershell
& $py $cli zotero --check
& $py $cli --library $lib zotero --match
```

检查结果中的桌面端版本和 API 版本是两个值。Zotero 10 使用 API v3。顶层记录数含独立笔记和独立附件，通常与论文篇数不同。连接失败时确认客户端已启动。返回 403 时检查本地 API 授权。

`--match` 通过 [Zotero 本地 API](https://www.zotero.org/support/dev/web_api/v3/local_api) 只读个人库，先核父键，再按 DOI 或唯一完整题名匹配。分页时校验总数和库版本。[Zotero 10](https://www.zotero.org/support/dev/zotero_10_for_developers) 还提供实例标识，程序会逐页比对，不把标识写入导出文件。遇到切换资料库或版本变化，等同步完成后重新运行。旧版接口未返回实例标识时仍可对照。

核对 `zotero/zotero_match.csv`，再在 Zotero 的“文件 → 导入”中选择 `zotero/zotero_import.ris`。RIS 记录本机 PDF 位置，导入后请核对作者、文献类型和附件。客户端可能复制附件。已有父条目时，在 Zotero 中手动添加对应的文件链接。公开版不直接修改 Zotero 库，也不需要安装插件。

**只需离线导出**时运行 `& $py $cli --library $lib zotero`。此模式按本地清单生成文件，不核对个人库。导入前请先查重。

## 运行记录

| 资料目录中的文件 | 用途 |
|---|---|
| `queue.csv` | 用户待办清单 |
| `_待入库/` | 已收件或人工保存的 PDF |
| `.literature/intake.json` | 自动收件与题录的本机对应关系 |
| `results.csv` | 编号、结果、原因、文件名、清单序号的逐次记录 |
| `library.csv` | 归档序号、题录、文件名、页数和 SHA-256 |
| `zotero/` | 每次导出更新的父条目对照表和 RIS |

**校验范围**　自动收件要求有 PDF 文件头，大小不超过 100 MiB，超过 2 页，首页有可提取文字。题名必须匹配首页标题区的完整一行或连续多行，遇到摘要、引言或参考文献等标记会停止匹配。忽略空白和标点，规范化后题名至少 6 个字符。扫描件、短篇、双语异名、标题前有引用格式的期刊和整本会议录可能需要人工核对。以上检查只验证文件和题名，正文完整性和版本仍需核读。

**网络与隐私**　只处理可信队列。开放下载按 HTTPS 地址访问公开来源，拒绝非公网地址。使用合成 DNS 的本机 TUN 若把可信公共站点解析为 `198.18.0.0/15`，确认本机网络配置后可在当前会话设置 `$env:LITERATURE_FAKE_IP="1"`。该选项仅对脚本列明的站点放行这个地址段，默认关闭，仍校验证书。不要公开资料目录、账号信息、浏览器配置、日志或 RIS。

**异常恢复**　退出码 0 表示本次命令没有待处理错误，重复条目可以跳过。1 表示有未完成的条目，2 表示输入或环境需要修正。若上次异常退出，先检查文件和 `library.csv`，确认无任务运行后再处理遗留的 `.literature/running.lock` 空目录，然后运行 `audit`。已归档文件不会被同名文件覆盖。

## 验证与打包

在仓库根目录执行以下命令。离线测试使用临时目录生成模拟资料，不依赖用户账号。

```powershell
py -3 -m pip install -r tests/requirements.txt
py -3 -m unittest discover -s tests
py -3 tools/package.py dist
```

构建脚本只收录明确列出的技能文件，生成 `literature-download.zip`、内容相同的 `literature-download.skill` 和 `SHA256SUMS.txt`。发布包不含论文、个人文献库、登录状态或运行记录。
