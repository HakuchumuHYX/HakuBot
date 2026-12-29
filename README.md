# HakuBot

基于 [NoneBot2](https://nonebot.dev/)（OneBot V11）的自用 QQ Bot，运行环境要求 Python 3.10+。

项目分为 `plugins/`、`core/` 和 `utils/` 三层。大部分插件接入了 `core/` 的开关、冷却与权限体系，如果要单独抽出来用需要注意解耦。插件不自带帮助命令，用法统一写在外部帮助站，群里发 `help` 只会回复 `config/help_plugin/config.json` 里的文本。

## 部署与配置

依赖由 `uv` 管理，基本启动流程：

```bash
cp -rn config-example/. config/   # 复制脱敏配置模板并按需填写
uv sync
uv run python bot.py
```

- 插件配置集中在 `config/<插件名>/config.json`（不入库），完整字段见 `config-example/`。
- 公共字体、Chromium 与抠图模型放在 `data/shared/`，图片渲染统一走 Chromium（模板在各插件的 `templates/` 下）。

### FlareSolverr（可选）

需要绕过 Cloudflare 质询的功能（`cs_event_sub` 的 HLTV 数据源，以及 `lunabot_imgexp` 的 SauceNAO / Ascii2D 搜图）共用外部 [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) 服务，地址和空闲释放时长填在 `config/flaresolverr/config.json`（`url` 留空即禁用）。最小 `compose.yaml` 参考：

```yaml
services:
  flaresolverr:
    image: ghcr.io/flaresolverr/flaresolverr:v3.5.2
    restart: unless-stopped
    mem_limit: 1024m
    memswap_limit: 1024m
    ports:
      - "127.0.0.1:8191:8191"
    environment:
      TZ: Asia/Shanghai
      LANG: en_US
      HEADLESS: "true"
      DISABLE_MEDIA: "true"
```

## 插件列表

部分插件移植或修改自 NoneBot / AstrBot 社区项目，对应来源在下方标出。

### PJSK

- [buaa_msm](plugins/buaa_msm)：MySekai 数据包分析，支持 QQ 私聊上传与网页端查看。
- [pjsk_event_summary](plugins/pjsk_event_summary)：活动剧情总结，数据来自 [MoeSekai-Hub](https://github.com/moe-sekai/MoeSekai-Hub/tree/main/story/detail/)。
- [pjsk_guess_card](plugins/pjsk_guess_card)：猜卡面与随机看卡面。
- [pjsk_guess_song](plugins/pjsk_guess_song)：猜歌与听歌，改自 [astrbot-plugin-pjsk-guess-song](https://github.com/nichinichisou0609/astrbot_plugin_pjsk_guess_song)。
- [sk_predict](plugins/sk_predict)：活动榜线预测图渲染，数据来自 [pjsk.moe](https://pjsk.moe/prediction/)。
- [pjskprofile_snowybot](plugins/pjskprofile_snowybot)：SnowyBot 版个人信息查询（已废弃）。

### CS

- [cs_event_sub](plugins/cs_event_sub)：CS 赛事与比赛推送，支持 [HLTV](https://www.hltv.org/) 与 5EPlay 双数据源，含手动查询与自动推送。
- [cs_stats](plugins/cs_stats)：CS 战绩查询与锐评，支持完美天梯、官匹与 5E。

### 工具与管理

- [add_friend](plugins/add_friend)：好友请求处理，指定群成员自动通过，其余转超管审核。
- [ai_assistant](plugins/ai_assistant)：群 AI 助手，支持对话与生图；联网搜索由模型自行决定，上游不支持联网生图时可用「生图联网」先搜再画。
- [alive_stat](plugins/alive_stat)：查看 Bot 运行时间与服务器状态。
- [analysis_bilibili](plugins/analysis_bilibili)：B 站链接解析，移植自 [nonebot-plugin-analysis-bilibili](https://github.com/mengshouer/nonebot_plugin_analysis_bilibili)。
- [daily_message](plugins/daily_message)：群聊定时消息推送。
- [help_plugin](plugins/help_plugin)：回复指向帮助站的说明文本。
- [image_processor](plugins/image_processor)：图像处理（GIF 倒放/变速、视频转 GIF、抠图、镜像、旋转、对称）。
- [lunabot_imgexp](plugins/lunabot_imgexp)：多源搜图与 [X](https://x.com/) 图片获取，解耦修改自 [lunabot](https://github.com/NeuraXmy/lunabot)。
- [pixiv_id_fetcher](plugins/pixiv_id_fetcher)：按 Pixiv ID 或链接取图，多页与 R18 走合并转发，动图转 GIF。
- [plugin_manager](plugins/plugin_manager)：群内插件开关、冷却与权限管理入口。
- [recall](plugins/recall)：让 Bot 主动撤回已发出的消息。
- [send_and_reply](plugins/send_and_reply)：群友私戳 Bot 主并由超管回复。
- [sticker_saver](plugins/sticker_saver)：动画表情保存，移植自 [nonebot-plugin-sticker-saver](https://github.com/colasama/nonebot-plugin-sticker-saver)。
- [stickers](plugins/stickers)：随机表情包，支持定向查看、群友投稿与超管管理。
- [webconsole_bridge](plugins/webconsole_bridge)：对接外部控制台，上报响应、告警日志与在线状态，并提供命令等级覆写接口。
- [welcome](plugins/welcome)：入群欢迎。

### 娱乐与互动

- [atri_reply](plugins/atri_reply)：关键词触发回复（ATRI 风格）。
- [deer_pipe](plugins/deer_pipe)：鹿签到，改自 [nonebot-plugin-deer-pipe](https://github.com/SamuNatsu/nonebot-plugin-deer-pipe)。
- [draw_lots](plugins/draw_lots)：抽签，改自 [nonebot-plugin-CyberSensoji](https://github.com/Raidenneox/nonebot_plugin_CyberSensoji)。
- [emoji_like](plugins/emoji_like)：给群消息贴表情。
- [groupmate_waifu](plugins/groupmate_waifu)：娶群友，改自 [nonebot-plugin-groupmate-waifu](https://github.com/KarisAya/nonebot-plugin-groupmate-waifu) 并重写了大部分逻辑。
- [identify](plugins/identify)：成分鉴定（0/1），每日刷新。
- [jrrp](plugins/jrrp)：今日人品，移植自 [nonebot-plugin-jrrp](https://github.com/SkyDynamic/nonebot-plugin-jrrp)。
- [plus_one](plugins/plus_one)：复读姬，改自 [nonebot-plugin-plus-one](https://github.com/yejue/nonebot-plugin-plus-one)。
- [poke_reply](plugins/poke_reply)：戳一戳回复，支持分群开关、投稿与超管管理。
- [setu_plugin](plugins/setu_plugin)：涩图获取，解耦自 [ATRI](https://github.com/Kyomotoi/ATRI)。
- [two_choices](plugins/two_choices)：二择。

### 统计与订阅

- [bili_dyn_sub](plugins/bili_dyn_sub)：B 站 UP 主动态订阅推送，参考 [nonebot-bison](https://github.com/MountainDash/nonebot-bison) 实现。
- [group_daily_analysis](plugins/group_daily_analysis)：每日群聊总结，重构自 [astrbot_plugin_qq_group_daily_analysis](https://github.com/SXP-Simon/astrbot_plugin_qq_group_daily_analysis)。
- [group_statistics](plugins/group_statistics)：当日群聊消息统计。
- [juya_daily_fetcher](plugins/juya_daily_fetcher)：[橘鸦 AI 早报](https://daily.juya.uk/) RSS 定时推送，渲染长图并合并转发。

## 参考与致谢

- 框架：[NoneBot2](https://github.com/nonebot/nonebot2)
- 参考项目：
  - [ATRI](https://github.com/Kyomotoi/ATRI)
  - [astrbot_plugin_qq_group_daily_analysis](https://github.com/SXP-Simon/astrbot_plugin_qq_group_daily_analysis)
  - [astrbot-plugin-pjsk-guess-song](https://github.com/nichinichisou0609/astrbot_plugin_pjsk_guess_song)
  - [astrbot-plugin-stickers](https://github.com/shiywhh/astrbot-plugin-sticker)
  - [lunabot](https://github.com/NeuraXmy/lunabot)
  - [nonebot-bison](https://github.com/MountainDash/nonebot-bison)
  - [nonebot-plugin-analysis-bilibili](https://github.com/mengshouer/nonebot_plugin_analysis_bilibili)
  - [nonebot-plugin-CyberSensoji](https://github.com/Raidenneox/nonebot_plugin_CyberSensoji)
  - [nonebot-plugin-deer-pipe](https://github.com/SamuNatsu/nonebot-plugin-deer-pipe)
  - [nonebot-plugin-groupmate-waifu](https://github.com/KarisAya/nonebot-plugin-groupmate-waifu)
  - [nonebot-plugin-jrrp](https://github.com/SkyDynamic/nonebot-plugin-jrrp)
  - [nonebot-plugin-plus-one](https://github.com/yejue/nonebot-plugin-plus-one)
  - [nonebot-plugin-sticker-saver](https://github.com/colasama/nonebot-plugin-sticker-saver)

## 许可

本仓库以 MIT 许可证发布。移植或修改自其他项目的插件，目录下附有原项目的 LICENSE，以该文件为准：

- **GPL-3.0**：[pjsk_guess_song](plugins/pjsk_guess_song)、[setu_plugin](plugins/setu_plugin)
- **AGPL-3.0**：[deer_pipe](plugins/deer_pipe)
- **MIT（保留原作者署名）**：[analysis_bilibili](plugins/analysis_bilibili)、[bili_dyn_sub](plugins/bili_dyn_sub)、[draw_lots](plugins/draw_lots)、[group_daily_analysis](plugins/group_daily_analysis)、[groupmate_waifu](plugins/groupmate_waifu)、[jrrp](plugins/jrrp)、[lunabot_imgexp](plugins/lunabot_imgexp)、[plus_one](plugins/plus_one)、[sticker_saver](plugins/sticker_saver)
