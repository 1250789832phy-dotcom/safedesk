# 第一张工单：本地素材库

## 使用 Infinite Canvas 作为创作入口

在 SafeDesk 仓库根目录双击 `启动无限画布.cmd`。首次运行前，需要安装 Node.js 22+，并在 `tools/infinite-canvas` 目录执行一次 `npm ci`。启动器会把 Infinite Canvas 与 SafeDesk 素材 API 都限制在本机，默认打开原生无限画布；插件首次启动时会自动安装到用户的 `%LOCALAPPDATA%\SafeDesk\InfiniteCanvas` 工作区并启用。

画布里的「SafeDesk 素材库」面板可按名称、项目、镜头或路径筛选，预览图片/视频并把素材作为原生画布节点插入。素材原件和 SQLite 索引仍保存在 SafeDesk 已选目录。关闭启动窗口会结束它启动的两个服务。旧的 `启动素材库.cmd` 和 SafeDesk 自带画布继续作为备用入口。

当前集成覆盖从素材库浏览到画布导入；画布生成的新素材自动回存 SafeDesk、对话归档和批量归档仍是后续工作。

项目、剧集、镜头按编号生成目录。导入复制原文件，以相对路径、SHA-256 和稳定 ID 建索引。底图、二采图和视频可用来源素材 ID 串起来。图像、视频按文件后缀接收，导入接口暂不检查编解码器。

在仓库根目录启动服务：

```powershell
.\.venv\Scripts\python.exe -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000/studio`。首次使用点 **选择或新建文件夹…**。在 Windows 窗口里选择现有文件夹，或点顶部的 **新建文件夹**。空文件夹能直接作为库；选普通非空目录时会建议使用里面的 `SafeDesk素材库` 子目录。返回页面，点 **确认并创建素材库** 后才初始化素材库。需要手工调用 API 时，可在 `/docs` 的 `studio` 区使用下列接口：

| 接口 | 填写内容 |
|---|---|
| `GET /studio/library` | 查看状态与推荐目录。没有推荐时，手选非 C 盘的新目录或空目录。 |
| `POST /studio/library` | `{"root": "E:\\SafeDesk素材库"}`，按实际权限改路径。 |
| `POST /studio/projects` | `{"title": "雨夜来信"}` |
| `POST /studio/episodes` | `parent_id` 用项目 ID，再填 `number: 1`、`title: "第一集"`。 |
| `POST /studio/shots` | `parent_id` 用剧集 ID，再填编号和镜头名。 |
| `POST /studio/assets` | `parent_id` 用镜头 ID；`source` 填本机文件绝对路径；`stage` 选 `reference` / `image` / `upscale` / `video`。派生素材可填同镜头的 `source_asset_id`。 |
| `GET /studio/items`、`GET /studio/assets` | 查看目录及素材。素材列表可传镜头 `parent_id`；路径失联时 `available` 为 `false`。 |
| `GET /studio/canvas`、`PUT /studio/canvas` | 读取或保存无限画布的节点位置和视口；节点只能引用当前素材库中的项目结构或素材 ID。 |
| `GET /studio/assets/{asset_id}/content` | 在本机同源页面预览已导入素材。 |

库设置默认保存在 `data/studio-settings.json`，SQLite 索引就在素材库内。首次确认后，服务记住路径和库 ID；原目录找不到或同盘符出现另一座库，都提示离线。此版未提供迁移或文件重连界面。导入时会计算哈希；列表中的 `available` 只代表路径上有文件，不会逐条重算哈希。

## 无限画布

素材库就绪后点 **打开无限画布**。画布按项目 → 剧集 → 镜头 → 素材显示当前库内容，图片显示缩略图，视频可直接预览。节点位置和缩放/平移视口自动保存到素材库 SQLite；移动节点只改变画布布局，不移动素材文件。导入或创建新内容后点 **刷新节点**。本地前端基于 MIT 许可的 `@xyflow/react`，运行时不依赖外部 CDN；对应的 React Flow 与 React 许可文本位于 `apps/web/canvas/licenses/`。

修改画布前端后，在仓库根目录执行：

```powershell
cd apps\web\canvas
npm ci
npm run build
```

## 复现实跑

以下脚本需要 FFmpeg，传入非 C 盘上一个**尚不存在**的目录。它生成两张同名图片、放大图和 MP4，在两个镜头导入五条素材记录，关闭第一个服务后启动新进程，用 HTTP 核对路径、哈希及来源，再用 FFmpeg 解码库内样本。

```powershell
.\.venv\Scripts\python.exe examples/studio/smoke_library.py 'E:\科研\safedesk\.tmp\studio-smoke-local'
```

2026-12-08 在 E 盘用构造样本跑通了上述流程，保留 `预期清单.json` 和 `实际结果.json`。本机运行环境的非 C 盘盘根未通过写入探测，实跑使用了手选的 E 盘子目录。真实项目素材的试用与人工耗时基线另行记录。
