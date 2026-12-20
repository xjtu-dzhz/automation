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
