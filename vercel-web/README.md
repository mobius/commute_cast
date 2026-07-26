# CommuteCast Vercel Web

这是 CommuteCast 的无状态播放端。Spark0/1/2 继续在 HomeLab 中完成 RSS 抓取、推荐分析、转写和章节生成；处理完成的数据发布到 Vercel Blob + Neon，播放时由 MiniMax 或 DeepSeek 提供流式讨论。

## Vercel 资源

在 Vercel Marketplace 中为项目连接：

1. Vercel Blob，创建私有 Store。
2. Neon Postgres。

连接后项目应获得 `BLOB_READ_WRITE_TOKEN` 和 `DATABASE_URL`。然后在 Project Settings → Environment Variables 添加：

```env
UPLOAD_SECRET=<随机长字符串>
COMMUTECAST_ACCESS_TOKEN=<可选；个人站点建议设置>

PLAYBACK_AI_PROVIDER=deepseek
STEPFUN_REALTIME_URL=wss://api.stepfun.com/step_plan/v1/realtime
STEPFUN_REALTIME_MODEL=stepaudio-2.5-realtime
MINIMAX_API_KEY=<MiniMax API Key>
MINIMAX_BASE_URL=https://api.minimaxi.com/v1
MINIMAX_MODEL=MiniMax-M3

DEEPSEEK_API_KEY=<DeepSeek API Key>
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
DEEPSEEK_MODEL=deepseek-v4-flash

STEPFUN_API_KEY=<StepFun API Key>
STEPFUN_REALTIME_MODEL=step-audio-2-mini
```

所有 Key 都是服务端变量，不要添加 `NEXT_PUBLIC_` 前缀。若同时配置两个文字供应商，播放器会显示供应商选择；语音讨论通过服务端桥接 StepFun Realtime，Key 不会发送到浏览器。

## 部署

将 Vercel 项目的 Root Directory 设置为 `vercel-web`，然后连接 GitHub 仓库。也可使用 CLI：

```bash
cd vercel-web
vercel link
vercel env pull .env.local
npm install
npm run build
vercel --prod
```

首次发布数据时，`POST /api/internal/publish-daily` 会自动建立所需的 Neon 表。

## Spark 发布配置

在 HomeLab 项目根目录的 `.env` 中添加：

```env
VERCEL_PUBLISH_URL=https://<你的域名>/api/internal/publish-daily
VERCEL_UPLOAD_SECRET=<与 Vercel UPLOAD_SECRET 相同>
```

预转写任务完成后会自动上传当天结果。也可以手动执行：

```bash
python3 scripts/publish_vercel.py
python3 scripts/publish_vercel.py --date 2026-07-27
```

或通过本地 CommuteCast API：

```bash
curl -X POST "http://localhost:8787/api/jobs/publish"
```

## 一天保留策略

发布采用“先写后切换”：

1. 上传当天所有字幕和章节 Blob。
2. upsert 当天节目元数据。
3. 所有内容成功后才切换当天推荐清单。
4. 删除其他日期的推荐记录。
5. 删除不再被当天推荐引用的节目、字幕和章节 Blob。

因此 Neon 和 Blob 只保留最新一天仍被引用的节目数据。Podcast 音频始终使用 RSS 的 `audio_url`，不会上传或复制到 Vercel。若某个 Blob 删除失败，对应的孤立节目行会暂时保留，并在下一次发布时重试，避免失去清理目标。

## 安全边界

- `UPLOAD_SECRET` 只授予 Spark 发布处理结果的权限。
- `COMMUTECAST_ACCESS_TOKEN` 设置后，读取推荐、字幕和调用讨论 API 都需要 Bearer Token。
- 播放端只接受 `minimax` 或 `deepseek` 名称，不接受浏览器传入的 API Base URL。
- Podcast 音频默认使用 RSS 原始 `audio_url`，不会复制到 Blob。
- 字幕和章节写入私有 Blob，只通过服务端 API 读取。
