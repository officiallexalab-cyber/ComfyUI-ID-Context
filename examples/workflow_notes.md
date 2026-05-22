# Workflow Notes

一个典型接法：

```text
Load Image
  -> Resolve Required IDs.original_image

Resolve Required IDs.ids_json
  -> Load Required ID Images.ids_json

Resolve Required IDs.original_image
  -> Load Required ID Images.original_image

Load Required ID Images.id_images
  -> Preview Image.images
```

`Load Required ID Images.id_images` 的第 1 张是被评论原图，后面依次是需要出现的 id 图。

如果后续节点可以分别接原图和 id 图，则直接使用：

```text
Resolve Required IDs.original_image
Load Required ID Images.id_images
```
