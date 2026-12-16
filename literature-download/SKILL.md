---
name: literature-download
description: 按 DOI、文献题名、公开 PDF 链接或 CSV 清单补取学术论文。适用于开放获取、通过用户授权的专用 Edge 或 Chrome 使用知网、纬度学术资源在线、ScienceDirect 等机构订阅，以及手动 PDF 的核验、去重、归档、Zotero 10 或旧版本地接口检查和题录对照。只需检索文献或撰写综述时无需启用。
---

# 文献下载自动化

先确认用户指定的清单、资料库和许可渠道。操作现有项目时先读项目的文献管理说明。以下命令中的 `<脚本>` 指本技能下的 `scripts/literature.py`。选择有 Python 3.10+ 的环境，先检查依赖。基本功能安装 `requirements.txt`，浏览器另用 `requirements-browser.txt`，在独立虚拟环境中安装即可。

## 1　先核对队列

使用资料库的绝对路径。项目已有专用入库脚本和自定义台账时，沿用项目流程，勿在原目录另建 `library.csv`。内置工具管理自己的 `library.csv`。新建资料库放在仓库和技能目录之外。

```text
python <脚本> --library <资料库> init
python <脚本> --library <资料库> check --list <队列>
```

队列用 UTF-8 CSV，参考 [样例](examples/queue.csv)。也可用每行一个 DOI 的 txt。编号用唯一的字母、数字、点、下划线或短横线组合。保留用户的原编号。字段依次为 `id,site,title,doi,url,author,year,sourcetitle,parent_key`。知网和纬度学术填准确题名。手工归档需原题名、第一作者和年份。只从可核实的原件或题录补齐字段。

## 2　按来源逐篇获取

- 已公开的全文优先走 `fetch --mode oa`。有公开直链填 `url`，另填题名或 DOI。只有 DOI 时由工具查询开放来源。用户主动提供 `UNPAYWALL_EMAIL` 才调用 Unpaywall。不要把邮箱、口令或会话参数写进队列。
- 机构订阅仅在用户授权后使用。先审查队列域名，只处理可信站点。用户本人在 Windows 双击 `scripts/启动下载专用浏览器.cmd`，在专用窗口登录。得到确认后运行 `fetch --mode browser`。浏览器队列的 `url` 应为文章详情页，或留空按站点和题名、DOI 查找。用 `--ids` 限定未取得的条目。交互终端可加 `--interactive` 让本人处理验证。
- 浏览器脚本仅连接本机专用端口 9333。不要读取配置、密码或 Cookie，不接管默认窗口，不截图。验证码、滑块、登录失效交给本人。购买、无权限、仅有 CAJ、匹配不清时停止该项，记录原因。网页要求另行确认时不替用户点击。
- 用户手工保存的 PDF 放在资料库的 `_待入库`。同一记录的自动收件不用再手工下载。脚本逐篇限速，勿并发或循环重试。每次专用窗口作业结束后提醒本人关闭该窗口。

```text
python <脚本> --library <资料库> fetch --mode oa --list <队列> --ids A01 A02
python <脚本> --library <资料库> fetch --mode browser --list <队列> --ids B01
```

## 3　分清下载、入库和题录匹配

先运行 `sync` 预览。脚本检查 PDF 文件头、页数大于 2、首页题名和文件哈希。文件过短、扫描件、同名版本或标题不唯一时回到原件核对。该筛查不能证明论文内容完整。只在用户要求归档时执行 `sync --apply`，它会以第一作者、年份和题名命名，通过复制校验和清单登记后移除收件目录中的那份文件。对照 `library.csv` 和 `audit` 确认结果。

```text
python <脚本> --library <资料库> sync --list <队列>
python <脚本> --library <资料库> sync --list <队列> --apply
python <脚本> --library <资料库> audit
```

## 4　检查 Zotero 并核对父条目

用户要求核对 Zotero 时，在客户端加载完成后检查本地 API。仅检查连接时只运行第一条，不创建资料库。若返回 403，提示在“设置 → 高级”允许本机其他应用与 Zotero 通信。报告时区分桌面版本、接口版本和个人库顶层记录数。独立笔记和独立附件也占顶层记录。

```text
python <脚本> zotero --check
python <脚本> --library <资料库> zotero --match
```

`--match` 只读个人库。Zotero 10 分页读取时校验实例标识，旧版按可用响应头核对。若读取过程中切换库或同步导致版本变化，先等库稳定再重试，不沿用旧结果。用户指定离线导出时运行 `python <脚本> --library <资料库> zotero`，注明父键未联网复核。

查看 `zotero/zotero_match.csv`，已有父键优先复用。待导入题录见 `zotero/zotero_import.ris`。交由本人在 Zotero 导入并核对附件，报告中区分导出、导入和附件已关联三种状态。

按编号逐项给出渠道、结果、文件名、清单号和待办。只报告真实完成的阶段。未取得全文的资料列出题名、作者年份、DOI 或公开入口与失败原因。资料库、运行日志、浏览器配置及包含绝对路径的 RIS 只留本机。
