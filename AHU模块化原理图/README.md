# AHU 模块化原理图工具

`schematic_engine.mjs` 绘制 SVG 图纸并记录线号，`build_viewer.mjs` 将图纸、说明和线号索引打包为一个可离线打开的 HTML 文件。阅读器支持点击导线查询用途、缩放、导出单张 SVG 及 A3 横向打印。

在本目录运行以下命令生成一张示例图，两个虚构端点由 `DEMO-01` 连接。运行需要 Node.js 18 或更高版本，无第三方依赖。

```sh
node build_example.mjs
```

打开 `图册输出/AHU模块化电气原理图.html`，点击线号或打开“查线号 / 用途”搜索 `DEMO-01`。如需指定示例输出位置，运行 `node build_example.mjs "<空目录路径>"`。生成时会更新目标目录中的同名文件。

要生成自己的图册，可以参照 `build_example.mjs` 调用绘图引擎，也可以在本地准备以下 JSON 文件，然后运行 `node build_viewer.mjs "<资料目录>"`。图册会直接嵌入 SVG，仅使用自己编写或已核验的内容。

| 文件 | 内容 |
| --- | --- |
| `drawings.json` | 图纸数组，每项包含 `id`、`title` 和 `svg`，可选 `subtitle`、`file` |
| `wires.json` | 线号数组，每项可填写 `module`、`wire`、`from`、`to`、`purpose`、`voltage` 和 `status`。用图纸的 `id` 填写 `module` |
| `viewer_config.json` | 可选，`title` 和 `notice` 分别指定图册标题和说明 |
