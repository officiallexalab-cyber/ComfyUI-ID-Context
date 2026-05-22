# ComfyUI-ID-Context

这个插件用于把“被评论原图 + 评论内容”推导成画面需要出现的全部 id，并自动加载这些 id 对应的参考图。

它实现的规则是：

1. 先加入被评论原图已经携带的 id：原图文案发布者，以及图中其他开 id 的人物。
2. 再加入评论侧 id：评论者本人，以及评论正文里出现的 `@用户`。
3. 按 `user_id` 去重。已经从原图出现过的 id，不会因为评论里再次 `@` 而重复出现。

## 安装

把整个 `ComfyUI-ID-Context` 文件夹复制到：

```text
ComfyUI/custom_nodes/ComfyUI-ID-Context
```

然后重启 ComfyUI。

节点会出现在：

```text
ID Context
```

## 节点

### Resolve Required IDs

输入：

- `original_image`：你上传的被评论原图。
- `original_author`：被评论原图文案发布者，例如 `@gaga`。
- `original_text`：被评论原图文案，例如 `我要住进榴莲王国`。
- `original_author_has_open_id`：原图发布者是否开 id。
- `original_open_ids`：原图已经携带的全部 id，一行一个或用逗号分隔。例如 `@gaga`。
- `commenter`：评论者，例如 `@teng`。
- `commenter_has_open_id`：评论者是否开 id。
- `comment_text`：评论正文，例如 `让 @alex 和 @gaga 抢着吃`。
- `comment_mentions_override`：可选。如果正文解析有歧义，可以在这里手动写评论正文里的 @ 用户。
- `id_map_file`：id 库映射文件，默认读取 `ComfyUI/input/id_images/id_map.json`。
- `id_map_json`：可选映射表，用于临时覆盖或补充 `id_map_file`。

有 `id_map_json` 时，插件会优先按映射表里的已知 `@name` 扫描评论正文。这样即使正文是 `把@gaga手里的榴莲想抢走`，也能识别成 `@gaga`，不会把后面的中文误吞进用户名里。

输出：

- `original_image`：原图透传。
- `ids_json`：结构化 id 列表，接给 `Load Required ID Images`。
- `ids_text`：一行一个 `user_id`，方便检查。
- `id_count`：id 数量。
- `debug_json`：调试信息。
- `prompt_text`：按图片顺序自动生成的文本描述。

`prompt_text` 示例：

```text
[Image1]是base_image
[Image2]是@gaga的user id anchor图
[Image3]是@teng的user id anchor图
[Image4]是@alex的user id anchor图
Original_Text_@gaga:“我要住进榴莲王国”
Comment_Text_@teng:“让 @alex 和 @gaga 抢着吃”
```

### Resolve Required IDs V2

新版解析节点，适配 `id_reference_sheet` 合并图方案。它和 `Resolve Required IDs` 的解析规则一致，但额外输出新版 Cast PE 文案。

输出：

- `original_image`：原图透传。
- `ids_json`：结构化 id 列表，接给 `Load ID Reference Sheet V2`。
- `ids_text`：一行一个 `user_id`，方便检查。
- `id_count`：id 数量。
- `debug_json`：调试信息。
- `legacy_prompt_text`：旧版 `[Image2] / [Image3] / [Image4]` 单图编号文案。
- `sheet_cast_input_text`：新版合并图文案，只承认真实输入的 `[Image1]` 和 `[Image2]`。

`sheet_cast_input_text` 示例：

```text
[Image1]是base_image，也是被评论的原图。
[Image2]是id_reference_sheet，它是一张由多个 user id anchor 图块组成的合并图。
请不要把 [Image2] 理解成单个用户；[Image2] 里面包含多个带文字标签的 ID 图块。

在 [Image2] 中：
- 标记为 "gaga" 的图块，是 @gaga 的 user id anchor 图
- 标记为 "alex" 的图块，是 @alex 的 user id anchor 图
- 标记为 "xyla" 的图块，是 @xyla 的 user id anchor 图
- 标记为 "teng" 的图块，是 @teng 的 user id anchor 图

Original_Text_@gaga:“我想变干净”
Comment_Text_@alex:“让 @xyla 和 @teng 帮你彻底洗车”
```

### Load Required ID Images

这个节点输出单个 IMAGE batch，直接接 `Preview Image` 就能翻页预览：

```text
第 1 张：base_image
第 2 张开始：自动加载到的 id anchor 图
```

ComfyUI 的 batch 需要同批图片尺寸一致，所以这个节点会按 `width` / `height` 和 `fit_mode` 统一画布尺寸。`fit_mode` 用 `contain` 时不会拉伸变形，只会补边。

输入：

- `original_image`：来自 `Resolve Required IDs.original_image`。
- `ids_json`：来自 `Resolve Required IDs`。
- `id_image_dir`：id 图目录。相对路径会从 ComfyUI 的 `input` 目录开始找。
- `id_map_file`：和上面相同的 id 库映射文件。
- `id_map_json`：可选临时覆盖或补充映射表。
- `filename_template`：默认 `{user_id}.png`。
- `extensions`：找不到模板文件时继续尝试的扩展名。
- `max_images`：最多加载多少张 id 图。
- `width` / `height`：输出 id 图统一尺寸。
- `fit_mode`：`contain` 保持完整并补边，`cover` 居中裁切，`stretch` 拉伸。
- `missing_mode`：找不到图时使用占位图、报错或跳过。

输出：

- `id_images`：`base_image + 所有 id 图` 组成的 IMAGE batch，可直接接 `Preview Image`。
- `id_masks`：对应 mask batch。
- `loaded_ids_json`：实际加载到的 id 信息。
- `loaded_files_json`：实际文件路径。
- `loaded_count`：加载数量。

典型连线：

```text
Resolve Required IDs.original_image
  -> Load Required ID Images.original_image

Resolve Required IDs.ids_json
  -> Load Required ID Images.ids_json

Load Required ID Images.id_images
  -> Preview Image.images
```

### Load ID Image Sheet

实验降本节点：不再把每张 id anchor 图分别作为独立图片上传，而是把本次需要的 id 图合成一张带标签的拼图。

推荐接法：

```text
Resolve Required IDs.original_image
  -> Load ID Image Sheet.original_image

Resolve Required IDs.ids_json
  -> Load ID Image Sheet.ids_json

Resolve Required IDs.prompt_text
  -> Load ID Image Sheet.cast_prompt_text
```

输出：

- `base_image`：原图透传，继续作为 Cast PE / Image PE 的第一张输入，也可以单独给 Director PE。
- `id_sheet_image`：最多 4 张 id anchor 图合成的一张拼图，每个格子顶部默认直接标注 `gaga`、`teng`、`alex` 这种 id 名称。
- `id_sheet_mask`：拼图 mask。
- `cast_input_text`：适合拼图实验的 Cast PE 文案，会先说明实际输入的是一张 id 拼图，再把 `[Image2]`、`[Image3]` 映射到拼图里标注的具体 id 名称。
- `legacy_cast_input_text`：原始编号文案，方便和旧链路 A/B。
- `loaded_ids_json` / `loaded_files_json` / `loaded_count`：实际加载结果。

`tile_label_mode` 可以切换拼图标签：

```text
user_id: 默认，拼图上直接写 gaga / teng / alex
handle: 拼图上写 @gaga / @teng / @alex
image_index_and_handle: 拼图上写 Image2 @gaga / Image3 @teng
```

这个节点适合测试：

```text
Cast PE: base_image + id_sheet_image + cast_input_text
Director PE: base_image 或纯文本 cast/director 结果
Image PE: base_image + id_sheet_image + Director PE prompt
```

注意：虽然模型实际只收到 2 张图，但 `cast_input_text` 会明确写出 `[Image2]` 对应拼图里标注为 `gaga` 的区块、`[Image3]` 对应拼图里标注为 `teng` 的区块，因此 Cast PE 文案仍然可以沿用原来的编号逻辑。

### Load ID Reference Sheet V2

新版拼图实验节点，专门用于 Nano Banana 2 这类会严格理解真实输入图片编号的模型。

和 `Load ID Image Sheet` 的区别是：

```text
旧版：仍然在文案里使用 [Image2] / [Image3] / [Image4] 表示不同 id
新版：只承认真实输入的 [Image1] 和 [Image2]
```

推荐接法：

```text
Resolve Required IDs V2.original_image
  -> Load ID Reference Sheet V2.original_image

Resolve Required IDs V2.ids_json
  -> Load ID Reference Sheet V2.ids_json
```

完整 Cast input 文案请直接使用：

```text
Resolve Required IDs V2.sheet_cast_input_text
```

`Load ID Reference Sheet V2` 只负责输出合并后的 ID 图，不再输出文本。

输出：

- `base_image`：真实输入图 1，也就是被评论原图。
- `id_reference_sheet`：真实输入图 2，也就是带 id 名称标签的合并 ID 图。
- `id_reference_sheet_mask`：合并图 mask。
- `loaded_ids_json` / `loaded_files_json` / `loaded_count`：实际加载结果。

推荐实验链路：

```text
Cast PE: Load ID Reference Sheet V2.base_image + Load ID Reference Sheet V2.id_reference_sheet + Resolve Required IDs V2.sheet_cast_input_text
Director PE: base_image 或纯文本
Image PE: base_image + id_reference_sheet + Director PE prompt
```

### Pack Original + ID Images

把原图和所有 id 图打包成一个 IMAGE batch。默认第一张是被评论原图，后面是各 id 图。

这对需要“多张参考图输入”的后续节点比较方便；如果后续节点本来就能分别接原图和 id 图，也可以不使用这个节点。

## id 库用法

推荐把全部 id 图统一放到：

```text
ComfyUI/input/id_images
```

并在同一个目录里维护一个：

```text
ComfyUI/input/id_images/id_map.json
```

节点的 `id_map_file` 默认就是：

```text
id_images/id_map.json
```

所以只要文件存在，插件会自动读取。

如果没有在 `ComfyUI/input/id_images` 找到对应目录或文件，节点也会自动 fallback 到插件目录里的：

```text
ComfyUI/custom_nodes/ComfyUI-ID-Context/id_images
```

因此从 GitHub clone 带有 `id_images` 的完整仓库后，也可以直接使用默认配置：

```text
id_image_dir: id_images
id_map_file: id_images/id_map.json
```

## id_map.json 示例

最简单可以不写映射表，插件会把 `@gaga` 当成 `gaga` 去找：

```text
ComfyUI/input/id_images/gaga.png
ComfyUI/input/id_images/teng.png
ComfyUI/input/id_images/alex.png
```

如果你的图片就直接命名为 id 编号，比如 `teng.png`，可以这样维护 `id_map.json`：

```json
{
  "@gaga": {
    "user_id": "gaga",
    "image": "gaga.png",
    "label": "@gaga"
  },
  "@teng": {
    "user_id": "teng",
    "image": "teng.png",
    "label": "@teng"
  },
  "@alex": {
    "user_id": "alex",
    "image": "alex.png",
    "label": "@alex"
  },
  "@xyla": {
    "user_id": "xyla",
    "image": "xyla.png",
    "label": "@xyla"
  }
}
```

对应文件放在：

```text
ComfyUI/input/id_images/gaga.png
ComfyUI/input/id_images/teng.png
ComfyUI/input/id_images/alex.png
ComfyUI/input/id_images/xyla.png
```

## 你图里 5 个 case 的结果

在无映射表时：

| case | 输出顺序 |
|---|---|
| case1 | `gaga`, `teng` |
| case2 | `gaga`, `teng` |
| case3 | `gaga`, `teng`, `alex` |
| case4 | `gaga`, `teng`, `alex` |
| case5 | `gaga`, `teng`, `alex`, `xyla` |

如果使用上面的映射表，输出仍然是图片 id 编号：

| case | 输出顺序 |
|---|---|
| case1 | `gaga`, `teng` |
| case2 | `gaga`, `teng` |
| case3 | `gaga`, `teng`, `alex` |
| case4 | `gaga`, `teng`, `alex` |
| case5 | `gaga`, `teng`, `alex`, `xyla` |
