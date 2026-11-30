# automation

[岱宗盒子](https://github.com/xjtu-dzhz/dzhz) 的社区自动化：公告、讨论区命令、插件市场索引、投票统计。业务脚本在 `scripts/`，可复用工作流在 `.github/workflows/`。

dzhz 的默认分支只保留事件入口，用 `uses: xjtu-dzhz/automation/.github/workflows/<name>.yml@<SHA>` 调用，并把同一个 SHA 传给 `ref`。`GITHUB_TOKEN` 属于调用方仓库，本仓库不存任何密钥。

## 更新

1. 在这里改脚本，推送后等 Test 通过。
2. 在 dzhz 的 `main` 把入口里的 SHA 换成新提交，提交信息带 `[skip ci]`，并同步到 `dev`。

被调用的工作流能拿到调用方传入的密钥，所以入口一律固定到完整 SHA，不用分支或 tag。

## 自检

```sh
python3 scripts/announce.py --self-test
python3 scripts/discussion_commands.py --self-test
```
