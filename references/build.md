# 构建与导出

下面的命令从任意工作目录运行。先把 `S`、`WORK`、`INPUT` 分别设为技能目录、独立工作目录和选定文件的绝对路径。脚本不覆盖已有输出。改动后使用新版本目录，核验通过再按用户指定位置交付。依赖放在隔离环境。设置 `export PYTHONDONTWRITEBYTECODE=1` 可避免在技能目录生成缓存。

## 选择路线

| 现有资料 | 应做什么 |
| --- | --- |
| STEP、STP、IGES、IGS | 用下面的 Open CASCADE 脚本读取装配实例和实体，保持原尺寸。原始图纸留作精确几何依据。 |
| SLDASM、SLDPRT、CATProduct、装配工程、Parasolid 等 | 找齐版本匹配的零件和引用。在具备对应导入器的本地 CAD 软件中另存带层级的 STEP AP242 或 AP214，核对实例数、孔位及配置。无法解析时索取中性格式，同时完成可读组件。 |
| STL、OBJ、PLY、OFF | 先用已知尺寸确认单位和轴。内置脚本只读取几何，导入时跳过 OBJ 材质库。需保留 UV、贴图、骨骼或复杂材质时，改用已有 DCC 工程或 Blender 转 GLB。 |
| GLB、glTF、FBX、Blender、USD | 已有可用 GLB 直接检查或打包。其他格式用对应原生工具处理贴图、实例、动作和单位，自包含后读回。避免反复三角化。 |
| URDF、MJCF、USD 机器人等 | 优先保留已有运动链、link 原点、关节限位、碰撞与惯量，检查资源路径和网格 scale。在原生格式或目标仿真器导入。现有定义比从 CAD 猜关节更可靠。 |
| 无法获得合适模型 | 先按[查图与溯源](sourcing.md)核实可用尺寸，按[多文件装配与二维尺寸重建](assembly.md)创建参数化重建件或明确标记的包络，再走上述对应路线。 |

## CAD 或网格到 GLB

`inventory.py` 仅需 Python 3.9+ 标准库，扫描文件、重复模型及命名疑点。STEP 的 `product_sample` 只抽取文件开头 4 MiB 内最多 12 组 PRODUCT 标识和名称，不可用作完整物料清单。它不解压、不解析 CAD 实体。`build_twin.py`、`compose_step.py` 和 `export_usd.py` 的文件头声明独立依赖。优先使用 uv 读取内联依赖或选用已装对应版本的隔离 Python。首次安装需要包源。用户要求离线时用现成工具或 `uv --offline`，不得向外发送素材。

只需要核实型号、安装尺寸或原始几何时，优先执行只读检查。它只生成私有 `report.json`。对 STEP/IGES 跳过三角化，记录每个实体的包围盒、有效性和解析圆柱面。

```bash
uv run --no-project --python 3.12 --script "$S/scripts/build_twin.py" \
  "$INPUT" --out "$WORK/check" --inspect-only --up Z --front=-Y
```

`parts[].cylindrical_faces` 列出直径、轴向、修剪参数范围和该范围对应的轴线端点。核对轴距时要合并同轴同径的分片。平行轴可用 `|(p₂−p₁) × 单位轴向|` 计算间距。圆柱面可能是轴、孔、倒圆或局部弧面。参数区间不一定等于有效孔深，通孔、内螺纹和沉孔仍需对照截面与图纸。样条拟合的圆柱可能不在清单中。网格输入只作几何检查且仍需指定单位。

下面示例的上方为源坐标 +Z，正面朝 −Y。执行前按真实设备替换。没有依据时可省略方向参数先生成诊断版并核对，默认轴会写入待核项。

```bash
mkdir -p "$WORK"
uv run --no-project --python 3.12 --script "$S/scripts/build_twin.py" \
  "$INPUT" --out "$WORK/base" --title "Instrument" --up Z --front=-Y
```

- `--model "商品号"` 只做文件名和 STEP 头的文字核对。`--title` 为可公开标题。`--up` 和 `--front` 选互相垂直的带符号轴，负方向用等号。前面板的外法向为正面。源坐标倾斜时先记录并应用刚体配准，勿镜像。输出工作系右手、毫米，+X 向右、+Y 向后、+Z 向上，原始零点不变。GLB 右手、米、Y 朝上，坐标为 `(x,z,-y)/1000`。
- 网格必须传 `--unit mm`、`cm`、`m` 或 `in`，CAD 单位由文件声明解析。仅在有独立证据时用 `--expected-mm 宽 深 高 --tolerance-mm 公差`，按工作系 XYZ 顺序填写数字。该阈值用于核验差异，不能当作实物制造公差。规格书的长宽高有时要换序。
- 弦偏差 `--chord-mm 0.10`，角偏差 `--angle-rad 0.22`。弧面或接口可局部细化。预览卡顿时先评估三角面数、重复实例和绘制调用，分装配导出并按视距简化。保留孔口、接触轮廓和可动件。精确量测回到 CAD。
- `base/report.json` 是私有核验表。阅读 `review`、`invalid_breps`、`parts`、`bounds_mm`、`display_bounds_mm`。实体校验失败会保留诊断结果并非零退出。检查残缺外部引用、壳体、纯曲线、逐面颜色和层级。显示网格按叶子拆分，装配路径记在报告，原约束和逐面样式不保证迁移。
- `base/rig.json` 含当前布局指纹。确认方向后按[装配、材质和回放](motion.md)编辑副本，再传 `--rig "$WORK/edited.json" --out "$WORK/final"` 重建。沿用同一输入、方向和单位。无覆盖需要时以 `base` 为结果。

## 自包含网页

已有兼容的依赖目录可直接用 `--modules` 指向它。否则在独立临时目录安装，不改用户项目。下列组合已作离线浏览器测试。`VIEW` 设为完成的构建目录。

```bash
DEPS="$(mktemp -d)"
npm install --prefix "$DEPS" --ignore-scripts --no-save --package-lock=false \
  --no-fund --no-audit three@0.180.0 esbuild@0.28.2 gltf-validator@2.0.0-dev.3.10
VIEW="$WORK/base"
node "$S/scripts/viewer.mjs" "$VIEW/model.glb" "$VIEW/index.html" \
  --modules "$DEPS/node_modules"
```

使用 Node 22 或兼容环境。省略 HTML 路径只做 GLB 校验，`--title` 可改网页标题。工具校验 GLB 后嵌入压缩数据、Three.js 与许可证，无需 CDN。网页用现代 WebGL 2 和 DecompressionStream，含相机预设、选件、聚焦、隔离和按需绘制。有动画才显示回放。含外部文件、Draco、Meshopt 或 KTX2 等依赖的模型，先用适合的工具解码、合并并复核。第三方 GLB 的命名、图像和 extras 会原样进入页面，交付前检查。大型多工位项目优先用主站原有加载器和分块资源，避免把所有轨迹塞入一个页面。

## 按需生成 OpenUSD

```bash
uv run --no-project --python 3.11 --script "$S/scripts/export_usd.py" \
  "$VIEW/model.glb" "$VIEW/model.usdc"
```

仅接收本技能生成且与同目录 `report.json` 摘要一致的 GLB。生成米制、Z 向上、带基础材质和刚体变换采样的可视资产。第三方 GLB 用对应 DCC 导入导出。目标为 Isaac Sim 等平台时，按已安装版本检查官方文档及目标导入器。单独做碰撞体、质量、惯量、关节、驱动与接触验证。避免同时用时间采样和物理解算器驱动同一物体。未在目标环境运行时明确记录。
