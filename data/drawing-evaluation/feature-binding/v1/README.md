# Drawing Feature Binding v1

M4 的离线金标集。它只验证“标注属于哪个物理特征”，不验证 OCR、工艺或报价。

每个 case 都显式给出 Observation 及期望的绑定状态。数据遵守两个保守原则：

- 相同文字、相同数值或相近 BBox 不能单独证明是同一 Feature；
- 旧 `subject_hint` 只是候选提示，不能直接升级成稳定绑定。
- 模型给出高绑定分数但没有箭头、引线、尺寸界线或视图几何证据时，仍保持待核。

当前 v1 全部是 CC0-1.0 合成夹具，不含客户图纸。`input_sha256` 固定
`observations` 的 canonical JSON；`owner_decision=accept` 表示金标已经过产品侧接纳。

新增真实图纸标注时，应先人工框出 Observation，再独立标注 Feature 身份和绑定状态。
