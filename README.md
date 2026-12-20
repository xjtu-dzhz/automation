# automation

[岱宗盒子](https://github.com/xjtu-dzhz/dzhz) 的社区自动化：公告、讨论区命令、插件市场索引、投票统计。业务脚本在 `scripts/`，可复用工作流在 `.github/workflows/`。

dzhz 的默认分支只保留事件入口，用 `uses: xjtu-dzhz/automation/.github/workflows/<name>.yml@<SHA>` 调用，并把同一个 SHA 传给 `ref`。`GITHUB_TOKEN` 属于调用方仓库，本仓库不存任何密钥。

## 更新

1. 在这里改脚本，推送后等 Test 通过。
2. 在 dzhz 的 `main` 把入口里的 SHA 换成新提交，提交信息带 `[skip ci]`，并同步到 `dev`。

被调用的工作流能拿到调用方传入的密钥，所以入口一律固定到完整 SHA，不用分支或 tag。

## 插件 ZIP 的 R2 镜像（可选）

在宿主的 workflow 中向本仓库的 `discussion-commands.yml` 传入这些配置：

| 类型 | 名称 | 用途 |
| --- | --- | --- |
| 输入 | `market_r2_account_id` | Cloudflare 账户 ID |
| 输入 | `market_r2_bucket` | 存放公开插件 ZIP 的独立 R2 桶 |
| 输入 | `market_r2_public_url` | 桶的 HTTPS 公开域名，如 `https://plugins.example.com` |
| Secret | `MARKET_R2_ACCESS_KEY_ID` | 仅授权该桶的 R2 S3 凭证 Access Key ID |
| Secret | `MARKET_R2_SECRET_ACCESS_KEY` | 同一凭证的 Secret Access Key |

全部留空会沿用原下载方式。启用后，`/update-market` 会先验签、核对公钥和版本，并提交带原始下载地址的市场索引。GitHub 接受这次更新后才上传 R2。对象路径为 `plugins/<id>/<versionCode>/<sha256>.zip`，重试不会覆盖已有对象。机器人从公开域名下载并核对 SHA-256 后，将 R2 设为主下载地址，保留原发布直链作为备用。如果镜像失败，新版仍可从已校验的原地址下载。`--dry-run` 只预览变更。

- 修复丢失的对象时，在对应版本的跟帖下运行 `/update-market --repair-mirror`，用同一份签名 ZIP 补齐镜像。
- 停用镜像时，先移除 R2 配置，保持现有公网域名可访问。使用每个已收录版本的原发布直链重新运行 `/update-market`，确认市场条目切回原地址后再下线域名。发布新版本时会清除上一版本的备用链接。
- 如果上传后运行中断或镜像链接提交失败，可能留下尚未被镜像链接引用的对象。重试同一版本会复用该对象。需要清理时，先暂停所有新的同步任务并等待已排队和运行中的任务结束，再核对当前索引。只删除索引中没有引用的对象，完成后恢复同步。

上传依赖 runner 上的 AWS CLI v2。生产环境使用桶的自定义域名。R2 只保存已发布的插件包。

## 插件下载量

dzhz 默认分支每日调用 `market-download-counts.yml`。任务用只读 `GITHUB_TOKEN` 查询公开 Release，
用 `MARKET_SYNC_TOKEN` 读写市场索引。
脚本按正式 Release 的插件 ZIP 附件累计下载次数，更新 `downloadCount`、`downloadCountUpdatedAt`
和记录实际统计来源的 `downloadCountOrigin`。它从实际下载地址识别来源，也支持条目指定 `downloadCountSource`。
并发上架或更新时重新读取当前分支。同一来源的查询失败时保留原值，来源改变时清除旧统计。

可从 dzhz 的 Actions 手动运行「Sync plugin download counts」。手动运行默认只预览，不提交索引。

## 自检

```sh
python3 scripts/announce.py --self-test
python3 scripts/discussion_commands.py --self-test
```

## 从 Issue 和 PR 评论建单

仅限仓库 triage 及以上的真人用户。支持 Issue 评论、PR 对话和 PR 行内评审评论。
新入口仅识别新评论里的 `/toissue`，编辑评论不触发。Discussion 继续使用原工作流和原语法。

```md
/toissue bug 1 m qt @alice

## 启动时崩溃

点击通知后立即闪退。
```

参数与 Discussion 共用解析器。类型为 bug 或 feature，优先级 0–3，规模 xs/s/m/l。
可选 q 加问题标签，t 进入待分诊。未指定 t 时，指定用户则进入进行中，否则待分配。
命令独占一行，之前只允许空行或以 `>` 开头的引用块，引用与命令之间留空行。
缩进代码、围栏、引用里的命令以及其他机器人命令都不执行。

1. 命令后空一行写 `## 标题`，再空一行写正文。显式标题优先，正文可以为空，不追加引用或父帖。
2. 没有显式标题时，可使用 GitHub 的引用回复，将引用放到命令之前。引用正文的首个有效文本行作为标题，全文作为正文。普通评论没有可靠的父评论 ID，来源链接指向保留引用的命令评论。
3. 行内回复只写命令时，采用该评审线程根评论的链接、首个有效文本行和全文。其他情况下缺少来源会提示补充，绝不复制整个 Issue 或 PR。无法提取文字时标题回退到编号和“评论”。每张单保留操作者与命令链接。

### 部署和重试

调用方在默认分支用 issue_comment.created 处理普通评论。行内事件在 PR 上只发无权限信号，
默认分支的 workflow_run 校验路径、事件、仓库、结果和数字 ID。两种入口都从调用仓库重新读取评论，
校验作者与事件操作者一致并实时查权限。写任务仅检出固定版本的 automation，不执行 PR 代码、不取产物，
不传入 Discussion 的密钥。调用方的行内信号文件必须为 `.github/workflows/toissue-review.yml`，监听 pull_request_review_comment.created，
命中命令时运行标题须为 `review-comment-${{ github.event.comment.id }}`，无关评论可以标为 ignored。
在 `.github/workflows/toissue.yml` 中通过 workflow_run.completed 监听该信号的工作流名称，
并将可复用工作流和 ref 同时固定到通过 Test 的提交。

- 写任务共用一个并发组，最多排队 100 个，检查回执和建单串行执行。超出队列的任务需重跑。
- 普通来源按 issue-comment 或 pr-comment 加命令评论 ID 去重。行内来源按 review-comment 加选中评论 ID 去重，多次直接转换同一根评论只创建一次。不同命令显式给出的内容或引用相互独立。已有单返回原结果，参数仅首次建单生效。
- 创建前先在原对话或行内线程写机器人回执，成功后更新为链接。重跑读取回执，不依赖搜索索引。创建请求明确被 HTTP 401/403 拒绝时，修复权限后可重跑。若响应丢失、返回部分错误或更新回执失败，重跑会分页核对所有状态的机器人 Issue 和来源标记。找不到时停止并提示人工核对，绝不自动重发创建请求。
- 请保留机器人回执及来源标记。若创建前中断，维护者确认没有同来源 Issue、也没有在途任务后，才能删除待核对回执并重跑原任务。删除回执、另发命令或改变来源可能破坏去重。无法读取评论或写回复时，任务失败，日志仅显示通用错误。
