# 小米电视 4S 蓝牙语音遥控器（`2717:32B8`）完整 GATT & Report Map 探明记录

> 采集方式：通过 [tools/probe_gatt_full.py](../tools/probe_gatt_full.py) 以**纯只读模式**（复制 `bonds.json` 到临时目录、不向任何特征值/描述符写入）在 Windows 88 + `RTL8851BU` (`usb:0bda:b851`) 实机采集。个人设备 MAC 已脱敏为 `18:BF:1C:**:**:**`。

## 1. 连接与基础信息

- **目标地址**：`18:BF:1C:**:**:**`
- **广播名 / 设备名**：`小米蓝牙语音遥控器`（`0x2A00`）
- **广播 RSSI**：`-30 dBm`（近距离桌面测试）
- **协商 ATT MTU**：`247`
- **连接参数**：`interval=7.5 ms, latency=0, supervision_timeout=2000 ms`
- **链路加密**：`True`（使用已有绑定密钥）
- **发现服务数**：`7`

> 注：上述实机采集时 `HCI_Read_RSSI_Command` 误传了 `connection_handle`，本次 RSSI 记录为广播阶段 `-30 dBm`；[tools/probe_gatt_full.py](../tools/probe_gatt_full.py) 现已修正为 `handle=connection.handle`（并补齐 `FFD2` 读值 MAC 脱敏）。

## 2. 结论：待探明矿藏 `0x004E..0x0086` 到底藏了什么？

1. **`0x2A4B`（147 字节）里没有任何隐藏鼠标、飞鼠或 IMU/陀螺仪报告**：仅定义了 `rid=1`（标准 8B 键盘 + 5-bit LED 输出）和 `rid=241 / 0xF1`（24-bit Consumer Control 按键位图）。
2. **`0x004F..0x0085` 空缺的 56 个属性句柄已全部查明**：
   - `rid=9`（`0x0052`, `Output`, `R|W`）与 `rid=10`（`0x0055`, `Feature`, `R|W|NOTIFY`, `CCCD=0x0001`）：额外的双向控制/事件通道（类似语音/厂商扩展）。
   - `rid=224..238`（`0xE0..0xEE`，`0x0059..0x0083`，共 **15 个** `Feature` 特征值，均 `R|W`）：Realtek Bee / 小米私有设备信息、配置与工厂/控制成对寄存器：
     - `rid=224 (0xE0, h=0x0059)`：`27 17 32 b8 36 02 56 19 a2 00 00 00`（明确包含 VID/PID `2717:32B8`）。
     - `rid=225 (0xE1, h=0x005C)`：`00 00 00 00 00 20`
     - `rid=227 (0xE3, h=0x0062)`：`02`
     - `rid=228 (0xE4, h=0x0065)`：`00 00 01`
     - `rid=230 (0xE6, h=0x006B)`：`00`
     - `rid=232 (0xE8, h=0x0071)`：`01 00 00 00 20 04 00 00 00 00 10 00 01`
     - `rid=234 (0xEA, h=0x0077)`：`00 00 00 00 00 00 00 00`
     - `rid=235 (0xEB, h=0x007A)`：`00 00 30`
     - `rid=237 (0xED, h=0x0080)`：`00`
     - `rid=226/229/231/233/236/238` 只读返回 `ATT_Error()`（典型的只写指令/受保护或需先发指令才能读的私有通道）。
3. **两个额外厂商服务**：
   - `0x0089..0x008E`：`0000D1FF-3C17-D293-8E48-14FE2E4DA212`（Realtek Bee 私有服务），含 `A001`（`WRITE_WITHOUT_RESPONSE|NOTIFY`, `CCCD=0x0000`）和 `A002`（`WRITE_WITHOUT_RESPONSE|WRITE`），常见于私有透传/语音/测试协议。
   - `0x008F..0xFFFF`：`0000D0FF-3C17-D293-8E48-14FE2E4DA212`（Realtek Bee OTA/DFU 服务），含 `FFD1..FFD5`、`FFD8`、`FFF1/FFF2`、`FFE0`（`FFD2` 为设备 MAC，`FFD3`=`01 90 10 d0` Patch 版本，`FFD4`=`63 00 00 10` App 版本，`FFE0` 为汇总版本信息）。
4. **工程结论**：
   - 严禁向 `0xD0FF` / `0xD1FF` / `rid=224..238` 盲写（有误触发 OTA/工厂态/变砖风险）。
   - 遥控器确实**没有任何隐藏 IMU 或原生鼠标报告**，桌面指针控制应采用零硬件改动的 **三层融合「语义虚空鼠」**（UIA/AX 语义磁吸 + 四象限二分瞬移 + 惯性微调与拖拽）。

## 3. 全量 7 个 GATT 服务概览

| 句柄范围 | UUID | 名称 / 说明 | 关键读值 / 备注 |
| :--- | :--- | :--- | :--- |
| `0x0001..0x0004` | `0x1801` | Generic Attribute (GATT) | `0x2A05` Service Changed (`INDICATE`) |
| `0x0005..0x000D` | `0x1800` | Generic Access (GAP) | 名称 `小米蓝牙语音遥控器`；Appearance `0x03C1`（Keyboard） |
| `0x000E..0x0011` | `0x180F` | Battery Service | `0x2A19` = `86%`（Notify 已开） |
| `0x0012..0x0024` | `0x180A` | Device Information (DIS) | `Realtek BT` / `Model XiaoMi` / `RTKBeeSerialNum` / HW `3.0` / FW `1.0.265.26` / SW `3.6.0.2` / PnP `vid=0x2717 pid=0x32B8 ver=0x0002` |
| `0x0025..0x0088` | `0x1812` | Human Interface Device (HID) | `0x2A4B` 147B；`rid=1..10`, `224..238`, `241`（见下表） |
| `0x0089..0x008E` | `0000D1FF-3C17-D293-8E48-14FE2E4DA212` | Realtek Bee 私有透传服务 | `A001` (`WNR|NOTIFY`), `A002` (`WNR|WRITE`) |
| `0x008F..0xFFFF` | `0000D0FF-3C17-D293-8E48-14FE2E4DA212` | Realtek Bee OTA / DFU 服务 | `FFD1`/`FFD8`/`FFF2` 写，`FFD2`=`18 bf 1c ** ** **`，`FFD3`=`01 90 10 d0`，`FFD4`=`63 00 00 10`，`FFF1`=`05 01 00 07 00 08 00 00 f0 0f 00 00` |

## 4. `0x1812` Report Map (`0x2A4B`) 解码摘要

| Report ID | 类型 | Usage Page | 位宽 | 逻辑范围 | 标志 | 用途 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `1` (`0x01`) | Input | Keyboard/Keypad (`0x07`) | 8 (1×8) | `0..1` | `Data,Var,Abs` | 修饰键 `0xE0..0xE7` |
| `1` (`0x01`) | Input | Keyboard/Keypad (`0x07`) | 8 (8×1) | `0..1` | `Const,Array,Abs` | 保留字节 |
| `1` (`0x01`) | Output | LEDs (`0x08`) | 5 (1×5) + 3 pad | `0..1` | `Data,Var,Abs` | 键盘指示灯 |
| `1` (`0x01`) | Input | Keyboard/Keypad (`0x07`) | 48 (8×6) | `0x28..0xFE` | `Data,Array,Abs` | 普通键码（含 `0xFE` 字节按有符号显示为 `-2`） |
| `241` (`0xF1`) | Input | Consumer (`0x0C`) | 24 (1×24) | `0..1` | `Data,Var,Abs` | 24-bit 媒体/消费控制位图（`0x00B5..0x022A`） |

原始 `0x2A4B`（147B）：
```text
05 01 09 06 a1 01 85 01 05 07 19 e0 29 e7 15 00 25 01 75 01 95 08 81 02 95 01 75 08 81 01 95 05 75 01 05 08 19 01 29 05 91 02 95 01 75 03 91 01 95 06 75 08 15 28 25 fe 05 07 19 28 29 fe 81 00 05 0c 09 01 a1 01 85 f1 15 00 25 01 75 01 95 18 09 b5 09 b6 09 b7 09 cd 09 e2 09 e5 09 e7 09 e9 09 ea 0a 52 01 0a 53 01 0a 54 01 0a 55 01 0a 83 01 0a 8a 01 0a 92 01 0a 94 01 0a 21 02 0a 23 02 0a 24 02 0a 25 02 0a 26 02 0a 27 02 0a 2a 02 81 02 c0 c0
```

## 5. `0x1812` 全量 `0x2A4D` Report 句柄表

- **已知使用**：`rid=1`（`0x0034`, Input, 键盘）、`rid=4`（`0x003F`, Feature, 开关麦）、`rid=5`（`0x0042`, Feature, 语音键控）、`rid=6/7/8`（`0x0046/4A/4E`, Feature, mSBC 音频流）、`rid=241`（`0x0086`, Input, 消费控制）。
- **其他常规报告**：`rid=2`（`0x0038`, Output）、`rid=3`（`0x003B`, Input, Notify）、`rid=9`（`0x0052`, Output）、`rid=10`（`0x0055`, Feature, Notify）。
- **私有 `0xE0..0xEE` 报告**：`0x0059`..`0x0083`（共 15 个 Feature `R|W`，见第 2 节）。
