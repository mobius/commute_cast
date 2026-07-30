# CommuteCast

每天早上 08:00，从你的 Podcast RSS 中找出最近节目，再由独立配置的预处理 AI 阅读节目简介/逐字稿并排序。短节目和长节目都会保留，选中一集后可边播放边通过另一套播放 AI 讨论。

> Vercel 混合部署正在 `vercel-web/` 中实现：HomeLab 负责每日预处理，Vercel 负责移动播放、Blob/Neon 内容分发和云端 AI 讨论。配置见 [`vercel-web/README.md`](vercel-web/README.md)。

## 已实现的闭环

- RSS 抓取与 SQLite 去重，支持 Podcasting 2.0 `<podcast:transcript>`（VTT、SRT、JSON、纯文本）。
- 预处理和播放讨论使用两套独立的 OpenAI-compatible 配置，可分别接入本地 Spark、OpenAI、DeepSeek、MiniMax、OpenRouter 或自定义供应商。
- 每天 08:00（默认 `Asia/Shanghai`）自动刷新、分析并生成 5 个候选；可选 ntfy 推送。
- 最近 10 天的推荐分析、字幕与章节会完整保留；更早的分析缓存自动清理。
- 内置一组偏投资、AI、科技和人生哲学的英文 RSS；节目卡片显示时长，由用户自行选择短节目或长节目。
- 喜欢、不喜欢、跳过、完播记录会作为下一次 AI 排序的反馈。
- 响应式 Web 播放器/PWA；选中没有逐字稿的节目时，可按需用 OpenAI 转录补齐讨论上下文。
- ChatGPT 实时语音采用 WebRTC。浏览器只把 SDP 发给本服务，长期 OpenAI API key 始终留在服务端。

## 架构

```mermaid
flowchart LR
  RSS[Podcast RSS] --> App[CommuteCast / FastAPI]
  App --> DB[(SQLite)]
  App --> Prep[Preprocess AI]
  App --> Discuss[Playback AI]
  App --> Voice[Local ASR + TTS node]
  Scheduler[08:00 Scheduler] --> App
  App --> Notify[ntfy 可选]
  Browser[手机 PWA + 播放器] --> App
  Browser -->|recorded voice turn| App
  Voice -->|transcript + speech| App
```

预处理 AI 负责推荐排序和语义章节，播放 AI 只负责收听期间的讨论回答；独立语音节点负责 Whisper 转写和 Qwen3-TTS 语音合成。两套 AI 默认都使用本地 Spark，也可以各自使用不同供应商和 API Key。

## 启动

1. 创建配置：

   ```bash
   cp .env.example .env
   ```

2. 在 `.env` 填入：

   - `OPENAI_API_KEY`：启用转录和实时语音；不填也能运行推荐与播放。
   - `PREPROCESS_AI_*`：推荐排序与章节生成使用的供应商、地址、模型和 API Key。
   - `PLAYBACK_AI_*`：播放讨论使用的供应商、地址、模型和 API Key。
   - `PODCAST_FEEDS`：可选，逗号分隔；留空使用内置英文订阅，也可启动后在网页设置中逐行修改。
   - `NTFY_URL`：可选；例如 HomeLab 内的 `http://ntfy.home/commute-cast`。
   - `COMMUTECAST_DOMAIN`：建议在 `.env` 设为内网 DNS 名，例如 `commutecast.home.arpa`。

3. 启动：

   ```bash
   docker compose up -d --build
   ```

4. 将 `COMMUTECAST_DOMAIN` 在路由器/Pi-hole/AdGuard Home 中解析到运行本项目的主机，打开 `https://commutecast.home.arpa`。

浏览器麦克风只允许 HTTPS 或 localhost。仓库中的 Caddy 默认签发内网证书；手机需要信任 Caddy 根证书。也可以把 app 的 `8787` 端口接到你现有、已有受信任证书的反向代理。HTTP `http://主机IP:8787` 可用于查看推荐和播放，但手机上不能启动麦克风。

若使用内置 Caddy，可导出根证书后安装到客户端：

```bash
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt ./commutecast-root.crt
```

## 首次使用

1. 打开右上角“设置”。
2. 写明喜欢的主题、语言和不想听的风格。
3. 每行添加一个 Podcast RSS，保存后应用会立即抓取并生成今天的推荐。
4. 点击“播放这一期”。若 RSS 没有逐字稿，应用会为这一集准备转录；完成后再开始语音讨论可获得完整上下文。

每天 08:00 后可直接打开 PWA 查看列表。配置 `NTFY_URL` 后，列表生成时还会收到带网页入口的通知。

## 运维与安全

- `/api/health` 会检查 DeepSeek 模型是否真实出现在 `/v1/models`，并显示下一次调度时间。
- 手动执行完整晨间任务：`POST /api/jobs/morning`。
- 数据保存在 `./data/commute-cast.db`，备份这个文件即可。
- `ANALYSIS_RETENTION_DAYS` 控制已分析内容的保留天数，默认 `10`。
- 只运行一个 Uvicorn worker；调度器内嵌于进程，多 worker 会导致重复执行。
- 当前版本没有账户系统，应仅暴露在可信 HomeLab/VPN 中，或在现有反向代理前加 SSO。
- 两套 AI 的 API Key 只从服务端环境变量读取；公共配置与浏览器接口只返回供应商和模型名称。
- 语音和转录会产生 OpenAI API 费用；只有主动选择节目/开启语音时才调用。DeepSeek 预分析完全走局域网。
- 未提供时长的节目不会进入推荐；节目没有最长时长限制。没有逐字稿且转录失败时，语音助手会明确只依据简介/AI 摘要，避免假装知道节目原文。

## 本地开发与测试

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
uvicorn app.main:app --reload --port 8787
pytest
```

核心环境变量见 [`.env.example`](./.env.example)。
