# 多文件装配与二维尺寸重建

`scripts/compose_step.py` 适合把多个已核实的 STEP 放到同一工作系，或用有标注的二维图重建简单支架、立柱、板件与安装孔。它生成派生 STEP，保留独立实体与重复实例。原装配包含的约束、颜色、原生特征树和内部零件名不会完整迁移。源总装齐全时优先直接读取。复杂自由曲面、螺纹、线束和运动约束用原生 CAD 或专用工具建立。

## 从已知尺寸建立配方

在私有工作目录创建 `assembly.json`，只使用本地已确认的几何和参数。每个 `evidence` 写入可追查到的图号、页码、实测记录或估算编号。按部件在来源表中区分原件、重建和包络。在可分享的名称里避免私有标识。下例用于验证生成流程，数字不代表任何设备。它建立一块有两个通孔的底板和两根相同的立柱。

```json
{
  "unit": "mm",
  "components": [
    {
      "id": "Support", "evidence": "Example A",
      "body": {"at_mm": [-50,-30,0], "box_mm": [100,60,8]},
      "cuts": [
        {"at_mm": [-40,0,-1], "diameter_mm": 6, "length_mm": 10},
        {"at_mm": [40,0,-1], "diameter_mm": 6, "length_mm": 10}
      ],
      "placements": [{"origin_mm": [0,0,0]}]
    },
    {
      "id": "Post", "evidence": "Example B",
      "body": {"at_mm": [0,0,0], "diameter_mm": 10, "length_mm": 15},
      "placements": [{"origin_mm": [-20,0,8]}, {"origin_mm": [20,0,8]}]
    }
  ]
}
```

- 所有坐标、尺寸均为毫米。`box_mm` 沿局部 XYZ 从最小角 `at_mm` 展开。圆柱以 `at_mm` 为底面中心，沿单位向量 `axis` 正向延伸，默认 +Z。`cuts` 依次减去同格式盒体或圆柱。通孔的切削体适当伸出两端避免布尔运算共面。盲孔根据实测深度定位。
- `placements` 列出该零件的装配实例。`origin_mm` 是局部原点在装配系的位置。`x_axis` 和 `z_axis` 为局部 +X、+Z 在装配系中的正交单位向量，默认不旋转。Y 由 `Z × X` 得到。若要把局部基准点 `p` 对到装配点 `q`，用 `origin_mm = q − R p`。例如绕世界 +X 转 90°，可用 `"x_axis":[1,0,0],"z_axis":[0,-1,0]`。
- 带入已有 STEP 时，在对应组件中用 `step` 和 `sha256` 取代 `body` 与 `cuts`，保留 `id`、`evidence` 和 `placements`。`step` 是本地文件绝对路径或相对配方的路径，摘要来自 `inventory.json`。此处使用原 STEP 解析出的毫米坐标，不会套用先前 GLB 的方向选项。组件应来自自包含原件。勿执行未经核验的外部配方。

## 构建和复核

```bash
uv run --no-project --python 3.12 --script "$S/scripts/compose_step.py" \
  "$WORK/assembly.json" "$WORK/derived.step"
uv run --no-project --python 3.12 --script "$S/scripts/build_twin.py" \
  "$WORK/derived.step" --up Z --front=-Y --out "$WORK/assembly-check" \
  --expected-mm 100 60 23 --title "Support assembly"
```

示例应有 3 个有效实体、2 种显示网格、外形 100 × 60 × 23 mm 和 80 mm 孔距。换设备时替换预期尺寸，缺外部依据时移除 `--expected-mm` 并明确标记。包围盒不会反映孔径或孔深，另用 CAD 测量、截面或体积检查。真实项目同时核对接口、安装方向、支承与最大运动空间。确认后按[构建与导出](build.md)继续。
