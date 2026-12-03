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

全部留空会沿用原下载方式。启用后，`/update-market` 会先验签、核对公钥和版本，再上传原 ZIP。对象路径为 `plugins/<id>/<versionCode>/<sha256>.zip`，重试不会覆盖已有对象。机器人通过公开域名重新下载并核对 SHA-256，再写入索引。R2 成为主下载地址，原发布直链作为备用。镜像失败时索引不会更新。`--dry-run` 只预览对象地址和索引变更。

停用镜像时，用原发布直链重新运行一次同版本的 `/update-market`，可将已收录版本切回原下载地址。发布新版本时会清除上一个版本的备用链接。

脚本先在 GitHub 创建待发布的提交，再上传 ZIP。上传或公开下载校验失败时，市场分支保持原样。如果上传后运行中断或分支更新失败，R2 可能暂时保留未被索引引用的对象。使用相同版本重试会复用该对象。清理前应确认没有同步任务仍在运行，并核对对象未被当前索引引用。

上传依赖 runner 上的 AWS CLI v2。生产环境使用桶的自定义域名。R2 只保存已发布的插件包。

## 自检

```sh
python3 scripts/announce.py --self-test
python3 scripts/discussion_commands.py --self-test
```
