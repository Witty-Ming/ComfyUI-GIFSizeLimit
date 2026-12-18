# ComfyUI-GIFSizeLimit

一个用于 ComfyUI 的 GIF 输出节点：把 IMAGE 帧序列保存为 GIF，并在遵守颜色数、最小短边和帧率底线的前提下，把文件大小压到指定上限以内。

- 节点显示名：`Save GIF (Size Limit / 自动限体积)`
- 节点注册名：`SaveGIFSizeLimited`
- 分类：`image/animation`
- 类型：输出节点（`OUTPUT_NODE = True`）
- 输出后在节点内显示 GIF 预览，原始文件保留完整动画，可在浏览器中打开预览地址播放
- 支持自定义保存目录（`save_dir`），并可选自动复制一份到 `TE_MAN` 资产库

## 安装

1. 打开终端，进入 ComfyUI 根目录并执行：

   ```bash
   git clone https://github.com/Witty-Ming/ComfyUI-GIFSizeLimit.git custom_nodes/ComfyUI-GIFSizeLimit
   ```

   也可以在本仓库页面选择 `Code` → `Download ZIP`，解压后将整个 `ComfyUI-GIFSizeLimit` 文件夹放入 `ComfyUI/custom_nodes/`。正确路径形如：`ComfyUI/custom_nodes/ComfyUI-GIFSizeLimit/__init__.py`。
2. 重启 ComfyUI，刷新浏览器页面。
3. 在节点菜单的 `image/animation` 分类中找到 `Save GIF (Size Limit / 自动限体积)`。

不需要单独安装 Python 包。运行环境使用 ComfyUI 自带的 NumPy、PyTorch，以及 `imageio_ffmpeg` 提供的 FFmpeg；如果找不到 FFmpeg，可设置环境变量 `FFMPEG_PATH` 或让 `ffmpeg` 位于系统 `PATH`。

## 输入参数

| 参数 | 类型 | 节点默认值 | 说明 |
|---|---|---|---|
| `images` | IMAGE | 必接 | 待输出的帧序列，形状为 `[B, H, W, C]`，至少包含 RGB 三通道 |
| `filename_prefix` | STRING | `gif/limited` | 相对于保存根目录的文件名前缀，可包含子目录；保存根目录由 `save_dir` 决定 |
| `fps` | FLOAT | `24.0` | 输入帧率，应与上游视频/帧序列一致 |
| `max_fps` | FLOAT | `12.0` | 输出帧率上限。按输入帧率与上限计算整数抽帧间隔，压缩时锁定输出帧率，不再为了减小体积继续降帧 |
| `max_size_mb` | FLOAT | `2.0` | 文件大小硬上限，按十进制 MB 计算，1 MB = 1,000,000 字节 |
| `colors` | COMBO | `auto（256→128）` | `auto（256→128）`、`256`、`128` 三选一 |
| `min_short_side` | INT | `240` | 压缩后的硬下限（像素）。界面最低只能填 240；低于 240 的值在后端也按 240 执行 |
| `save_dir` | STRING | 空 | 保存根目录。留空使用 `ComfyUI/output`；填写运行 ComfyUI 的机器上的绝对路径（例如 `H:\GIF成品`）则改用该目录，仍按 `filename_prefix` 组织子目录和文件名 |
| `asset_library` | BOOLEAN | `true` | 是否在 GIF 成功定稿后额外复制一份到 `TE_MAN` 资产库。界面显示为“保存到 TE_MAN 资产库 / 不保存到资产库”开关 |
| `asset_project` | STRING | `默认项目` | 入库项目；目录不存在时自动创建 |
| `asset_category` | STRING | `GIF` | 入库分类；目录不存在时自动创建，也可改为 `人物`、`产品` 等已有分类 |

要固定 24 fps 输出，请将 `fps` 和 `max_fps` 都设为 24；仅设 `max_fps=24` 而输入是其他帧率时，输出会是“不超过 24 的最高整数抽帧帧率”。

## 压缩规则

1. **帧率固定**：先按输入帧率除以 `max_fps` 向上取整得到整数抽帧间隔 `step`，只保留间隔为 `step` 的帧，输出帧率固定为“输入帧率 / step”，之后不再为了压缩继续减帧或改变帧率。输入 `fps=24`、`max_fps=24` 时 `step=1`，保持全部帧和 24 fps。
2. **优先保留颜色和尺寸**：`auto（256→128）` 先用 256 色调色板，在宽高比允许的范围内尽量保留原始分辨率；原图超限时逐步缩小尺寸，但短边绝不降到 `min_short_side` 以下。原图短边本来就不足 240 时，会放大到至少 240（例如 64×64 输入得到 240×240）。
3. **必要时刻才降到 128 色**：只有 256 色缩到最小短边仍超限时才尝试 128 色。128 色是自动降级的最低档，不会自动降到 64/32 色。手动选 `256` 或 `128` 则固定该颜色数，不会自动降色。
4. **无法达标就报错**：触到底线仍不能装入大小上限时，节点抛出 `RuntimeError`，不会写出超限 GIF，也不会突破帧率、颜色数或最小短边限制。`min_short_side` 没有 100 或更小的档位；这时可提高 `max_size_mb`、主动调低 `max_fps`（让节点按更低输出帧率抽帧），或调整颜色策略。调低 `max_fps` 是用户显式授权降帧；节点不会在后台自行继续降帧。
5. **输出尺寸**：保持宽高比附近并调整为偶数宽高，以兼容 GIF/FFmpeg；最终会核对实际文件字节数和短边是否达标。上限和 240 下限都是硬限制。

256 色档使用不抖动调色板；128 色档使用 Bayer 抖动（尺度 5）。GIF 单帧调色板最多 256 色，`colors` 是调色板策略选项，不是可省略的输入。

## 预览、保存位置与资产库

### 节点内预览

保存成功后，节点用 ComfyUI 前端标准的 `ui.images` 输出显示 GIF，无需额外接预览节点，自定义 `save_dir` 的输出同样能预览。预览地址 `/gif_size_limit/preview/<token>.gif` 返回**刚保存的原始 GIF 字节**，不是静态首帧，也不是重新压缩或转码的副本；把它作为图片在浏览器中打开，会按 GIF 自身的循环设置播放动画。

在实测的 `comfyui-frontend-package 1.61.21` 经典 LiteGraph 节点画布中，节点内显示的是首帧缩略图，画布不会逐帧重绘动画。这只是该前端画布的显示方式，保存的文件、预览地址和资产库中的 GIF 都保持完整动画。只读预览地址每次执行随机生成，服务端保留最近 1024 条；旧预览地址在服务重启或被淘汰后失效，重新执行即可。预览路由返回 `404` 表示该次结果未登记或对应文件已不在原处。

### 保存位置

- `save_dir` 留空：保存根目录是 `ComfyUI/output`。
- `save_dir` 填绝对路径：保存根目录改为该目录，文件仍放在 `<save_dir>/<filename_prefix 的目录部分>/` 下，文件名仍为 `basename_00001_.gif` 形式。例如 `filename_prefix="gif/limited"`、`save_dir="H:\成品"` 会得到 `H:\成品\gif\limited_00001_.gif`。想直接放在 `H:\成品` 根目录，把 `filename_prefix` 改为不带目录的名称（如 `limited`）。
- 绝对路径指**运行 ComfyUI 的机器**上的路径，不是浏览器所在电脑的路径。支持 `%USERPROFILE%` 等环境变量；`~` 也可展开。相对路径会被拒绝并报错，不会悄悄写到某个未知目录。目录不存在时自动创建。
- 自定义目录不受浏览器直接访问，预览统一走上面的节点预览路由。ComfyUI 原生资产面板对 `output` 目录以外的文件可能不建立条目，这不影响磁盘文件或节点预览。

### 保存到 `TE_MAN` 资产库

- `asset_library=true`（默认）时，只有 GIF 限体积成功并写入保存位置后，才额外复制到 `input/TE_MAN/<asset_project>/<asset_category>/`。不修改或移动原文件，也不会把资产库副本计入大小预算：两份文件完全相同，均不超过上限。
- 默认入库位置是 `input/TE_MAN/默认项目/GIF/`。可在节点上修改项目、分类；运行中的 `TE_MAN` 素材库会把它识别为 `kind=image`、`content_type=image/gif` 的 GIF。项目、分类不存在会自动创建；名称里的 `<>:"/\|?*` 等路径非法字符会替换为下划线。`TE_MAN` 素材库自己的列表缩略图可能是静态首帧，这不影响库中原始 GIF 的完整动画。
- 资产库同名文件不会被覆盖：已有 `name.gif` 时新副本依次命名为 `name_1.gif`、`name_2.gif`……
- `TE_MAN` 是可选集成：若 `input/TE_MAN` 不存在，GIF 仍正常保存到目标目录，`gif_info` 中 `asset_saved=false`、`asset_error` 给出原因，节点不报错。若目录存在但复制失败（如权限、磁盘空间不足），原 GIF 保留并报错提示已保存的位置，不会误报入库成功。不需要入库时把 `asset_library` 关闭即可，此时不要求资产库目录存在。

## 输出

- 文件默认保存到 `ComfyUI/output/` 下的 `filename_prefix` 目录；填写 `save_dir` 时保存到该目录下相应子目录。文件名形如 `basename_00001_.gif`，同名时自动递增编号。
- 节点 UI 通过 `ui.images` 返回 GIF 预览项（含 `filename`、`subfolder`、`type`、`url`、`format`、`width`、`height`、`file_size`、`frame_rate`、`colors`、`fullpath` 等字段），并返回一个名为 `gif_info` 的 JSON 字符串。
- `gif_info` 的编码字段包括 `width`、`height`、`fps`、`fps_locked`、`source_fps`、`frame_step`、`frames`、`colors`、`colors_requested`、`colors_reduced`、`dither`、`min_short_side`、`short_side`、`size_bytes`、`max_bytes`、`encode_attempts`。文件字段包括 `filename`、`subfolder`、`fullpath`（最终保存位置）、`save_root`（实际保存根目录）、`custom_save_dir`（是否使用了自定义目录）。
- `gif_info` 的资产库字段包括 `asset_library_requested`（是否开启）、`asset_saved`（是否确认入库）、`asset_project`、`asset_category`、`asset_path`（入库副本完整路径，未入库时为空字符串）、`asset_error`（未入库或目录缺失时的说明）。下游节点或 API 可读取这个 JSON 确认最终结果与入库状态。
- 编码采用 FFmpeg 调色板流程，长片需要多次试编码来确定尺寸，耗时可能比普通 GIF 导出长。

## 通过 API / 第三方平台调用

所有控件输入都列在 `required` 中。即使带默认值，提交 API 格式的 prompt 时也必须在 `inputs` 里显式给出每个字段，包括 `colors`、`min_short_side`，以及用于预览/保存的 `save_dir`、`asset_library`、`asset_project`、`asset_category`。旧模板只传前五个字段会被 ComfyUI 校验阶段拒绝，报错类似 `Required input is missing: colors`，后续版本新增字段缺失时同样会提示对应字段名；请使用最新节点定义生成 API 模板。在官方图形界面里打开旧工作流时，缺少的新控件会采用节点默认值。

`inputs` 中与默认工作流对应的示例片段：

```json
{
  "filename_prefix": "gif/limited",
  "fps": 24.0,
  "max_fps": 24.0,
  "max_size_mb": 2.0,
  "colors": "auto（256→128）",
  "min_short_side": 240,
  "save_dir": "",
  "asset_library": true,
  "asset_project": "默认项目",
  "asset_category": "GIF"
}
```

`images` 按实际连线填写。把 `save_dir` 设为自定义绝对路径时，JSON 里 Windows 反斜杠要写成双反斜杠，例如 `"save_dir": "H:\\GIF成品"`，也可以使用正斜杠 `H:/GIF成品`。`asset_library` 是 JSON 布尔值 `true` / `false`，不是字符串。`colors` 的自动选项字符串含全角括号和箭头，完整值是 `auto（256→128）`；也可以直接传 `256` 或 `128`。`min_short_side` 仍须显式传入；传 100、16 等更小值会被后端按 240 执行，传 0、负数或非整数会报错。如果第三方平台缓存了旧节点定义或旧 API 工作流，需要更新其节点信息并补齐这些字段。

## 实测参考

以下是在同一台机器运行环境中的校准结果，**不是对所有 GIF 的尺寸或码率承诺**。不同素材的压缩率不同，以实际输出的 `gif_info` 和文件大小为最终依据。

### 硬下限 240 的边界验证

- 64×64、8 帧的合成帧序列，`fps=8`、`max_fps=24`、`colors=256`、上限 2 MB：不传 `min_short_side`、传 100 或 16，均输出 **240×240**、256 色、91,059 字节；传 300 输出 **300×300**、256 色、115,253 字节。8 帧全部保留。
- 64×36、8 帧的横向合成帧序列，默认下限：输出 **428×240**、256 色、127,129 字节，短边为 240。

### 真实视频：240 下限与 2 MB、24 fps 同时要求的取舍

测试素材为 124 帧、1920×1088 的 RGB 视频帧，`fps=24`，`max_fps=24`，`max_size_mb=2`，`colors=auto（256→128）`，`min_short_side=240`：

- 缩到允许的最小尺寸 **424×240** 时，实测 256 色试编码为 **8,245,241 字节（约 8.25 MB）**，128 色试编码仍为 **4,749,082 字节（约 4.75 MB）**，均超过 2 MB。
- 因此节点按规则抛出 `RuntimeError`，不会输出低于 240 的 GIF，也不会偷偷改成低帧率或超出 2 MB。这个素材在此节点里无法同时锁 24 fps、只用 2 MB 并保证短边 240；128 色不足时可选固定 256 色，但需要同时给足预算或调整帧率。

同一素材、同一 2 MB 上限和 240 下限下，显式调整参数的其他实测：

| `max_fps` | `colors` | `max_size_mb` | 实测结果 |
|---|---|---|---|
| 6 | `auto（256→128）` | 2 | 424×240、6 fps、31 帧、128 色、1,638,864 字节 |
| 6 | `256` | 2 | 即使降到 424×240、6 fps 仍超限，报错；此组合未能在 2 MB 内保留 256 色 |
| 4 | `auto（256→128）` 或 `256` | 2 | 520×294、4 fps、21 帧、256 色、1,992,358 字节 |
| 24 | `auto（256→128）` | 9.5 | 460×260、24 fps、124 帧、256 色、9,473,411 字节 |

调低 `max_fps` 会按整数间隔抽帧，从而降低输出帧率；上表只帮助估算取舍，实际输出取决于素材复杂度、运动量、时长与配色。

## 仓库文件

- `__init__.py`：ComfyUI 注册入口
- `nodes.py`：节点界面、参数校验、命名与文件发布
- `gif_encoder.py`：抽帧、FFmpeg 调色板编码、尺寸搜索和硬上限检查
- `README.md`：本说明
