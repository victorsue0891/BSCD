# Main Board（MB）↔ Raspberry Pi 通訊、逾時與繪圖對照

2026-12-18 更新 CV 先降後升掃描與電壓換算。MB 指 ESP32 主板。本文描述本專案的 Pi 程式，現場 Pi 版本與 `FW1108_GPT改` 的韌體內容仍須另行核對。

現有文件另有 [三段握手協定](HANDSHAKE.md)、[ESP32 測試與 Debug SOP](ESP32-DEBUG-SOP.md) 及 [Connect 更新 SOP](CONNECT-SOP.md)。本文將命令交談、無回應判斷與資料顯示規則集中在一起，供雙方聯調。

**目前沒有待機心跳或持續的 MB 存活查詢。**「USB 串口開著」、「曾經完成握手」與「MB 現在仍有回應」是三件不同的事。握手完成後，若 MB 靜默、但作業系統沒有回報串口錯誤，Pi 可能繼續顯示「握手完成」，這是目前實作的限制。

## 1. 傳輸格式

| 項目 | 目前設定／規則 |
|---|---|
| Pi 串口 | `/dev/ttyUSB0`，也可由連線設定或 `--port` 指定 |
| UART | 115200、8N1、無流量控制 |
| 傳輸內容 | ASCII 文字，以 LF 分行；可接收 CRLF，單獨 CR 不算完整行 |
| Pi 送出換行 | 預設 LF（`0A`）；連線設定可選 CRLF（`0D 0A`） |
| 握手版本 | 字串 `028`，不是 `28`；其他版本不能開始實機 CV |
| 握手行 | 不可帶 ESP_LOG 前綴、ANSI 顏色或註解；完整行收到後才處理 |
| 接收方式 | 一次 read 不等於一行；Pi 先保存原始 bytes，再處理拆包／黏包 |

Pi 回覆 ACK 的完整 bytes 為 `b"FW_ACK 028\n"`，LF 模式共 11 bytes。Qt 回報命令排入佇列或寫出，不等於 MB 已收到；主板回應必須另外確認。

## 2. 正常 CV 交談流程

```mermaid
sequenceDiagram
    participant MB as ESP32 Main Board
    participant PI as Raspberry Pi
    participant User as 操作者
    MB->>PI: FW_VERSION: 028（週期廣播）
    PI->>MB: FW_ACK 028
    MB->>PI: READY 028
    Note over PI: 握手完成；待機沒有心跳查詢
    User->>PI: 設定 CV／RGB／選孔，按 Start
    PI->>MB: APPCFG_RST 15 2500 -2500 1024
    MB->>PI: APPCFG_RST OK
    MB->>PI: REAL_STEP=1024 STEP_TIME=651
    MB->>PI: APPVREF_RST=512 APPVBASE_RST=0
    PI->>MB: VRE_XSCAN_FDU 5 255 255 255 1
    MB->>PI: VRE_XSCAN_FDU OK
    MB->>PI: XSCAN_FDU START T:40175
    loop 本欄量測資料
        MB->>PI: XS_FDU (1/1): X,Y VRE=... AVG=... T:...
    end
    MB->>PI: XSCAN_FDU END T:... ELAPSED:...
    Note over PI: 有下一欄就送下一欄掃描；否則保存並完成
    User->>PI: 點選有資料的孔位
    Note over PI: 顯示該孔掃描電壓與 AVG 原始值曲線
```

數值為既有 FW 028 紀錄範例，不是要求所有設定都回相同數值；圖中的 `...` 是說明用佔位，實際回覆必須是符合格式的數值。以上訊息均須包含換行。

| 階段 | Pi 傳送／等待 | 轉入下一階段的條件 |
|---|---|---|
| 開埠 | 等待 `FW_VERSION: 028` | 完整且支援的版本行；尚未收到版本時不送 ACK |
| 握手 | 送 `FW_ACK 028`，等待 `READY 028` | 相符 READY 到達才解鎖；重試與期限見第 4 節 |
| 設定畫面 | 修改數值或按 Next | 此時不送設定命令；按 Start 才送 |
| `configuring` | `APPCFG_RST SLOPE V1 V2 STEP_RES` | `APPCFG_RST OK` 加上 `REAL_STEP`、`STEP_TIME`、`APPVREF_RST`、`APPVBASE_RST` 四個欄位全部收齊 |
| `await_start` | `VRE_XSCAN_FDU X R G B 1` | 必須收到 `XSCAN_FDU START T:<整數>`；`VRE_XSCAN_FDU OK` 只是紀錄，單獨收到不會進入 running |
| `running` | 接收 `XS_FDU` 樣本 | 只接受目前排程欄的孔位；每筆有效樣本加入該孔資料 |
| 正常 END | 接收 `XSCAN_FDU END T:<整數> ELAPSED:<整數>` | 本欄每孔至少一筆才視為欄完成；並非完整筆數驗證 |
| 多欄 | 按 X 由小到大逐欄送掃描命令 | 上一欄 END 後才送下一欄；同批共用設定，不逐欄重送 APPCFG_RST |
| 全批完成 | 無下一欄 | 停止量測計時、保存 metadata／CSV，進入 complete |

設定回覆可不同順序，但須符合目前解析器的行格式。可直接使用圖中的 `REAL_STEP=... STEP_TIME=...` 與 `APPVREF_RST=... APPVBASE_RST=...` 兩行；只把任意名稱／欄位塞入除錯文字，不一定會被辨識。

例如只送獨立的 `STEP_TIME=651` 或 `APPVBASE_RST=0`，目前解析器不會將該行辨識為設定回覆。設定行的辨識入口為 `SLOPE=`、`REAL_STEP=` 或 `APPVREF_RST=`，再從同一行取出整數欄位。若 `FW1108_GPT改` 改了輸出格式，需提供實際原文比對。

## 3. Stop 與異常交談

```text
操作者按 Stop
Pi -> MB: Q\n
Pi 進入 stopping，等待最多 8 秒
MB -> Pi: XSCAN_FDU END T:<整數> ELAPSED:<整數>\n
Pi 標示 interrupted，保留已接收資料
```

目前沒有 `Q_ACK`／`STOP_OK` 這類停止確認協定。若 MB 使用其他文字回報停止，需核對格式，不能假定 Pi 已辨識。

量測中遇到逾時、無效樣本、未排程孔位、主板重新宣告版本／boot 或串口錯誤時，Pi 進入 `fault`，嘗試送 Q 並保留部分資料；不重送掃描、不自動續測。Stop 的 8 秒等待若逾時，也會進入 fault，因此可能再看到一次 Q。Q 寫出或收到 END，仍不能單獨證明主板的電壓／光源實際輸出已關閉。

量測中的文字若含獨立的 `ERROR`、`ERR`、`FAIL`、`FAILED`、`BUSY`、`INVALID`（不分大小寫），目前會被歸為設備錯誤。例如先前 `SD diag card init failed` 的 `failed` 會觸發此規則。這是廣泛的錯誤辨識，不能據此認定每一條診斷錯誤都必然影響量測；是否調整分類仍需 MB 工程師定義訊息嚴重性。

## 4. MB 沒回應時，Pi 會怎樣？

| 當時狀態 | 等待什麼／多久 | 現行行為 |
|---|---|---|
| 啟動時串口不存在 | 啟動自動連線每 2 秒嘗試 | 顯示等待裝置，不會開始量測；使用者切換連線模式可取消重試 |
| 串口已開，但從未收到有效 FW | 沒有「首次 FW 等待逾時」 | 可持續顯示「串口已開啟 · 等待主板版本」，不因靜默自動判斷斷線 |
| 已收到 FW，等待 READY | 從首次有效 FW 起 8 秒 | 每隔至少 500 ms 重送 ACK；期滿顯示握手逾時，鎖定 Start；重複 FW 不延長期限 |
| 握手完成、尚未 Start | **沒有心跳／閒置回應期限** | 沒有串口錯誤或新事件時，可能持續顯示「握手完成 · READY 028」；它是既有握手結果，不是即時存活證明 |
| configuring | 收齊設定回覆，8 秒 | 期滿進入 fault、嘗試 Q、停止狀態待確認；收到部分設定不重設 8 秒期限 |
| await_start | 等待 START，8 秒 | 期滿進入 fault；單獨的 OK 不代表開始，也不重設期限 |
| running | 從進入 running 或最後一筆有效當欄樣本起，30 秒 | 期滿進入 fault、嘗試 Q；FW、READY、一般除錯行或不完整 bytes 不當成有效量測樣本來續期 |
| stopping | 等待 END，8 秒 | 期滿進入 fault；仍需操作者確認主板停止 |
| complete／interrupted 後待機 | **沒有持續存活檢查** | 主板之後靜默但串口仍開著，不會僅因沒有資料而顯示斷線 |
| USB／串口錯誤被作業系統回報 | 依錯誤事件，不是上述固定計時 | 顯示「連線異常／停止狀態待確認」；部分錯誤會將串口標為未連線，但畫面優先顯示故障狀態，不一定直接寫「斷線」 |

上述為主機 timer 策略，實際提示時間仍受事件迴圈排程影響。初次連線成功後再次斷線，目前不自動重連／續測。

running 的 30 秒檢查是「有效樣本靜默」期限，不是整欄或整批量測總時長上限。若 MB 持續送有效樣本但一直沒有 END，目前不會因總時間過長而自動結束；正常量測等待 END 也不是套用 Stop 的 8 秒期限。

因此「MB 沒回應卻沒顯示斷線」需要先區分：

1. **待機／完成後**：符合目前沒有心跳的限制，不能直接以畫面顯示握手完成判定 MB 正常。
2. **正在等待設定／START／END 或量測樣本**：應依表中的期限觸發 fault；如果超過期限仍無異常，需提供現場 commit、最後狀態、完整診斷及時間線，查是否執行不同版本或程式事件迴圈受阻。
3. **MB 停機但 USB 裝置仍維持開啟**：僅依串口開啟旗標無法證明 MB 有回應，需要 MB 端可確認的存活訊息。

若要求待機也能判斷「MB 無回應」，後續需另訂心跳／狀態查詢協定與回覆期限，並區分「串口不存在」、「主板無回應」、「量測逾時」。不能只把待機一段時間沒資料直接當成故障，因為正常待機本來可能沒有資料。本次僅補文件，**未新增心跳命令或改動逾時行為**。

## 5. MB 傳來的樣本，如何變成 CSV 與畫面？

以下為 FDU 預期格式範例，實際回覆待主板驗證。

```text
XS_FDU (1/1): 5,0 VRE=0 AVG=3.526562 T:42324
```

| 訊息欄位 | Pi 內部／CSV | 畫面用途 |
|---|---|---|
| `(1/1)` | `cycle=1`、`total_cycles=1` | 依 cycle 分成曲線；＋／− 控制顯示的循環數 |
| `5,0` | X=5、Y=0；孔位 `6A` | X 是欄、Y 是列，從 0 起算；不可交換 X／Y |
| `VRE=0` | `vre_raw=0.0` | 在 FDU 轉折點，水平軸顯示該批次的掃描上限電壓 |
| `AVG=3.526562` | `avg_raw=3.526562` | **垂直軸**，直接使用 AVG 原始值；Pi 不在此重新平均或換算電流 |
| `T:42324` | `t_raw=42324` | CV 不把 T 當水平軸；同循環 T 倒退時，繪圖斷開線段避免跨接 |
| 完整原文 | `raw_line`；診斷中的 RX line／bytes | 用於核對解析與接收證據 |

實機與模擬 CV 的 CSV 欄位如下，末欄對應圖上的 `Voltage (V)`。

```text
well,x,y,cycle,total_cycles,vre_raw,avg_raw,t_raw,raw_line,voltage_v
```

### 掃描電壓換算

按 Start 後，Pi 先送 `APPCFG_RST` 設定速率、電壓上下限及階數。方向由每欄的 `VRE_XSCAN_FDU` 決定，上下限參數位置不交換。依 V9 命令定義，1024 階先由 1023 降至 0，再從 0 升至 1023。去程對應圖的左到右，回程由右到左。實機量測期間收到 FUD 的 OK、START、樣本或 END 時，Pi 會報方向不符並嘗試送 Q，不自動重送或改用 FUD。舊 FUD 紀錄仍可重播。

畫面與 CSV 使用同批次 `metadata.json` 的 `config` 和 `cv_scan`。V9 與模擬採單向 N 個階位，含兩端。實機若首筆 VRE 明確等於設定階數 N，也接受以 N 為最高階碼。只依第一筆選定 N−1 或 N，整批固定，記錄於 `cv_scan.vre_at_lower_mv`。電壓代表設定值，不含 VREF 偏移、增益或硬體校正。

```text
最高階碼 = cv_scan.vre_at_lower_mv
voltage_v = (upper_mv − vre_raw × (upper_mv − lower_mv) / 最高階碼) / 1000
```

例如 `APPCFG_RST 15 2500 -2500 1024` 時每階約 4.888 mV。VRE 依序為 1023、512、511、0 時，電壓約為 −2.5、−0.00244、+0.00244、+2.5 V。若去程與回程都各含 1024 筆，總共 2048 筆。舊紀錄 `RefTxt1006.txt` 的 FUD 只到 512，套用舊分母 512 到階碼 1023 會讓上限誤顯示為 7.49 V。

若實機某孔首筆 VRE 不是預期最高階碼，或後續階碼超出範圍，Pi 仍保存樣本，並將本批切換成 VRE 原值顯示與匯出。查看 `metadata.json` 的 `voltage_warning` 和診斷事件 `cv_voltage_warning`，核對實際韌體的起點、轉折點及階碼定義。

### 顯示規則

- 點選有資料的孔位才進入該孔曲線頁；不是整欄混成同一條曲線。
- 每個 cycle 的資料以**接收順序**連線，沒有將所有點依 VRE 重新排序；上掃與下掃保留原順序。
- 實機與模擬 CV 的 X 軸涵蓋完整設定範圍。若只掃到一半，曲線停在對應的電壓。Y 軸依可見資料自動縮放。
- 文字重播的設定為佔位值，X 軸沿用 VRE 原值。文字重播與 CA 的 CSV 均保留原欄位，不新增 `voltage_v`。
- 沒有做電流校正、背景扣除、平滑、抽掉異常值、逐點去重或上／下掃重新排序。座標會縮放到像素，刻度文字會格式化，但量測值不因此被修改。
- `REAL_STEP`、`STEP_TIME`、`APPVREF_RST`、`APPVBASE_RST` 有保存為設定回覆，目前**沒有用它們推導電壓／電流換算公式**。
- CA 實機未啟用；CA 模擬的水平軸才使用原始 T。實機 CV 也沒有套用模擬模式的四組排名分色。

因此，工程師回報「MB SD、Pi 保存資料相等」可以支持數據傳遞一致，但仍需要核對同批次、同孔位、同循環、筆數與順序；它不能單獨證明繪圖的軸定義、換算與需要的結果畫面一致。也不能只因畫面不符合預期就斷定 MB 傳錯或 Pi 畫錯。

## 6. 如何還原實驗當次的交談過程

1. 在 Pi「通訊紀錄」匯出涵蓋異常的診斷 ZIP。若程式重啟過，前後兩個工作階段都要提供；UI 訊息只有最近 500 行，而且不是所有樣本／除錯行都顯示，不能只提供畫面上的幾行文字。
2. 先看 `summary.txt`／`manifest.json` 的時間範圍、`pruned_segments`、`dropped_records`、`write_failed`。紀錄有缺漏時，沒有看到某行不等於 MB 沒送。
3. 從 `events.log` 找 `handshake_state`、`measurement_state`、`response_timeout`、`fault`、`serial_error`；先確定當時 Pi 等待的是哪個階段。
4. 用 `uart.txt`／`uart.jsonl` 對照 Pi TX 與 MB RX；需要確認換行／亂碼時看 `uart_rx_bytes`、`uart_tx_queued` 的 `data_hex`。`uart_tx_attempt` 或 queued／written 不等於 MB 已收到。
5. 同一工作階段用 `seq` 與 `elapsed_s` 排列事件、計算間隔；主機 `host_time` 方便對照現場操作，但可能受校時影響。MB 的 T 與 Pi elapsed_s 不是同一時鐘，不可直接相減。
6. 另外附該批次 `metadata.json` 與各孔 CSV；診斷 ZIP 不會自動包含量測 CSV。`settings_reply.diagnostics_session` 可連回診斷工作階段。

可用以下時間線格式回報（填實際事件，不要填預期事件）：

| Pi elapsed_s | 方向／事件 | 原文或內容 |
|---|---|---|
| … | MB → Pi | FW_VERSION: 028 |
| … | Pi → MB | FW_ACK 028；queued 完整？written 幾 bytes？ |
| … | MB → Pi | READY 028 |
| … | Pi 狀態 | configuring |
| … | Pi → MB | APPCFG_RST … |
| … | MB → Pi | 實際設定回覆各行 |
| … | Pi → MB | VRE_XSCAN_FDU … |
| … | MB → Pi | START／最後一筆有效樣本／END |
| … | Pi 狀態 | response_timeout／fault／complete，或尚無事件 |

檢查無回應時，不要再用另一個程式讀同一串口，否則可能競爭接收，改變原本要觀察的問題。服務／系統 journal 收集方式見 [Debug SOP](ESP32-DEBUG-SOP.md)。

## 7. `FW1108_GPT改` 本次還需要的對照資料

目前提供給 Pi 專案的主板資料是 V9 說明與 `RefTxt1006.txt`，未找到 `FW1108_GPT改` 的原始碼或資料格式文件。這個名稱不能直接等同 UART 的版本字串；若其實際回覆不再是 `FW_VERSION: 028`，目前 Pi 會判定版本不支援。

請提供同一次實驗的下列資料，才能分辨是傳輸／解析、韌體值的定義，或結果畫面需求的問題：

1. MB 的 firmware build／燒錄檔識別、實際 FW_VERSION 字串，以及 Pi 的 commit（有無本機修改）。
2. MB SD 原始檔、Pi 診斷 ZIP、同批次 metadata／同一孔 CSV。
3. Pi 實際曲線截圖，以及「需要的結果畫面」範例；註明同一孔、循環、上／下掃範圍。
4. 確認該版主板的 VRE 範圍符合單向階數，並提供 AVG／T 的定義、單位及適用的校正公式。
5. 未顯示斷線發生在待機、按 Start 後、量測中或完成後？MB 多久沒有回應？最後一行是什麼？USB 裝置當時是否仍存在？

可先逐筆核對 MB 的 VRE、AVG 與 CSV 的 `vre_raw`、`avg_raw`，再依同批設定檢查 `voltage_v` 與畫面座標。

## 程式依據

| 程式 | 對照內容 |
|---|---|
| [transports.py](../instrument_ui/transports.py) | 串口開關、換行、原始 RX／TX、錯誤事件 |
| [protocol.py](../instrument_ui/protocol.py) | 握手、設定回覆、樣本／START／END 的文字格式 |
| [controller.py](../instrument_ui/controller.py) | 握手狀態、8 秒／30 秒計時、設定屏障、逐欄排程與停止 |
| [domain.py](../instrument_ui/domain.py) | CV 掃描電壓換算與欄位單位 |
| [widgets.py](../instrument_ui/widgets.py) | 單孔繪圖、掃描電壓與 AVG 軸、循環與接收順序 |
| [storage.py](../instrument_ui/storage.py) | CSV 欄位與批次紀錄 |
| [diagnostics.py](../instrument_ui/diagnostics.py) | 診斷事件、分段保存、快照匯出與缺漏資訊 |
