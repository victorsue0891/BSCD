# ESP32 ↔ Pi 握手協定：FW_VERSION／FW_ACK／READY

握手後的 CV 命令順序、無回應／斷線判斷與繪圖欄位，見 [MB ↔ Pi 完整通訊對照](MB-PI-PROTOCOL.md)。目前待機沒有持續心跳，READY 是握手結果，不是持續存活保證。

2026-11-28 起，實機 Start 改以三段握手為必要條件。**舊版僅送 FW_VERSION、沒有處理 FW_ACK／回覆 READY 的 ESP32 韌體，無法使用新版 Pi 開始實機量測。** 請先讓 ESP32 工程師完成本文件的韌體修改，再安排雙方更新及驗證；模擬模式與舊紀錄重播不受影響。

此 repository 實作 Pi 端，未包含可修改／燒錄的 ESP32 韌體原始碼。以下是交付 ESP32 工程師的介面契約與參考邏輯，並非已燒錄的韌體。

## 訊息格式與順序

串口維持 `/dev/ttyUSB0`、115200、8N1、無流量控制。訊息使用 ASCII，每行以 LF 或 CRLF 結尾；Pi 送出換行依 `--line-ending` 或連線設定決定，預設 LF。版本固定為三位字串 `028`，不是 `28`。

```mermaid
sequenceDiagram
    participant ESP as ESP32
    participant Pi as Raspberry Pi
    loop 尚未收到有效 FW_ACK
        ESP->>Pi: FW_VERSION: 028
    end
    Pi->>ESP: FW_ACK 028
    Note over ESP: 停止版本廣播，確認初始化完成並進入待命
    ESP->>Pi: READY 028
    Note over Pi: 解鎖實機 Start（仍需選孔等條件）
```

線上實際文字：

```text
ESP32 -> Pi: FW_VERSION: 028\n
Pi -> ESP32: FW_ACK 028\n
ESP32 -> Pi: READY 028\n
```

上面的 `\n` 表示換行位元組 `0x0A`，不是反斜線與 n 兩個字元。握手行不得加 ESP_LOG 前綴、ANSI 顏色、時間戳或尾端註解。例如 `I (123) BSCD: READY 028`、`READY 028 OK`、`FW_VERSION: 028 <-- version` 都不能完成實機握手。歷史重播仍容許參考紀錄的人工作註。

Pi 容許行首／行尾的空白或 Tab；訊息名稱區分大小寫。每個命令須收齊完整行才處理；同一次 read 可能包含多行，一行也可能拆成多次 read。

## ESP32 端需要修改的行為

1. 啟動後進入「等待 Pi 確認」狀態，週期性傳送 `FW_VERSION: 028`，同時持續接收命令。**建議版本廣播間隔 500 ms**，不需要 10 ms；若沿用 10 ms，Pi 也會限制 ACK 速率，且保留原始接收紀錄。
2. 只接受完整且版本相符的 `FW_ACK 028`。錯誤版本／不完整命令不應停止正確版本廣播。
3. 收到有效 ACK 後停止版本廣播。確認必要初始化已完成、主板確實能接收設定與掃描命令後，才送 `READY 028` 並進入待命。ACK 不是開始掃描命令，不應啟動電壓／光源／量測。
4. 若初始化尚未完成，保持處理接收，不要先送 READY。Pi 的等待期限為收到有效 FW 起 8 秒；正常初始化若需要更久，請在整合測試中提出時序資料協調，而不是假送 READY。
5. **重複 ACK 必須可安全處理。** 待命時再次收到 `FW_ACK 028`，應再次回覆 `READY 028`，但不得重新初始化、重啟或開始掃描。這是 READY 遺失時的恢復方式。
6. READY 之後不要繼續廣播 FW_VERSION。停止廣播與送 READY 需協調傳送順序，避免另一個 timer/task 在 READY 後又插入舊的版本廣播。
7. 量測開始後，重複 ACK 不得干擾量測。可針對已完成握手的相同版本再次回 READY；Pi 會忽略同版本重複 READY。不要因 ACK 重複而重置掃描狀態。
8. 主板 Reset 後重新進入版本廣播狀態，不能沿用重啟前的握手旗標。停止及量測命令維持原有契約，不新增任何自動開始掃描行為。

ESP32 參考邏輯（需整合到既有接收／排程程式，不可直接當可編譯韌體）：

```text
on_boot:
    ack_received = false
    start_version_announcement_timer(500 ms)

on_version_announcement_timer:
    if not ack_received:
        send_line("FW_VERSION: 028")

on_complete_command("FW_ACK 028"):
    ack_received = true
    stop_version_announcement_timer()
    if initialization_complete:
        send_line("READY 028")
    # 重複 ACK 走相同路徑，不重置硬體或掃描。

on_initialization_completed:
    if ack_received:
        send_line("READY 028")

on_measurement_command:
    # 仍依既有設定／掃描／停止流程處理，不由 ACK 啟動量測。
```

## Pi 已實作的狀態與重試規則

| 狀態／輸入 | Pi 動作 |
|---|---|
| 串口剛開啟 | 清除舊握手結果，等待完整版本行，不主動送版本查詢。 |
| 收到支援的 FW_VERSION | 立即送第一次 `FW_ACK 028`，進入「已收到 FW 028 · 等待 READY 028」。Start 維持鎖定。 |
| 等待 READY | 每隔至少 500 ms 重送 ACK；重複 FW 不額外密集回覆，也不重設等待期限。 |
| 8 秒內收到相符 READY | 停止 ACK 重試，顯示「握手完成 · READY 028」。Start 仍須滿足已選孔、非忙碌、無舊批次等原有條件。 |
| 從首次有效 FW 起滿 8 秒仍無有效 READY | 顯示握手逾時，停止重送，鎖定 Start；遲到 READY 或持續 FW 都不解除逾時。重新連線後再試。 |
| 尚未收到 FW／尚未送 ACK 就先收到 READY | 記錄並忽略，不解鎖。 |
| FW 版本不是 028 | 不送 ACK、顯示版本不支援；若尚未進入失敗鎖定，之後收到 028 可重新握手。 |
| 等待中／完成後收到其他版本 READY | 握手失敗；量測中則進入原有故障停止流程。 |
| 格式不正確的握手行 | 保留原文與忽略原因，不解鎖，也不延長期限。 |
| 完成後重複 READY 028 | 忽略，不重新設定、不重啟量測，也不再送 ACK。 |
| 完成後、尚未量測時又收到 FW_VERSION | 視為主板重新要求握手，立刻鎖定 Start，重新確認版本／ACK／READY。 |
| 量測中收到 FW_VERSION 或辨識到主板 boot | 進入 fault、保留部分資料、嘗試送 Q；不自動握手或續測。需操作者確認主板停止、清除連線再重連。 |
| 串口錯誤／ACK 傳送失敗 | 清除就緒狀態、停止握手重試，依既有停止狀態待確認流程恢復。 |
| 主動斷線／關閉程式／切換模擬或重播 | 停止握手 timer；下次實機連線必須重新握手。 |

ACK 排入／寫出只是 Pi 傳送進度；**READY 才是此協定的主板待命回覆**，不是單看 Qt `bytesWritten` 就解鎖。重試最多約 16 次（0～7.5 秒，實際可能因排程延遲而較少），截止時間不會因收到更多 FW 或其他文字延長。

逾時後，若同一串口仍可用且 Pi 收到明確的主板 boot 訊息（`ESP-ROM:` 或 `rst:0x...`），閒置狀態可重新等待 FW 開始新一輪；有故障停止鎖定時仍必須由操作者先確認停止。

## 重新連線與相容性限制

- Pi 程式重啟／重新連線時，會忘記前一次握手。若 ESP32 已停止版本廣播，它需要透過主板 Reset 或其既有新連線偵測重新開始廣播。本協定沒有新增 `GET_FW` 等查詢，也不假設 USB DTR／開埠一定會讓主板 Reset。
- 初次開機若主板先啟動，重複版本廣播應涵蓋 Pi 尚未開埠的時間。初次連線成功後 USB 再斷線，Pi 仍需手動重連，不會自動恢復量測。
- 只有一次 FW、沒有 READY 的舊韌體會停在握手逾時；不提供「只收到 FW 就放行」的回退。更新 Pi 前請先準備相容 ESP32 韌體，並保留舊 Pi 版本作配套還原。
- 協定沒有 session nonce，READY 表示當前接收順序中的回覆，不能用來證明韌體檔案身分，也無法識別所有跨會話延遲訊息。仍需記錄實際韌體 build／燒錄檔識別。
- 模擬模式不送這些實機命令；歷史 `RefTxt1006.txt` 即使沒有 READY 仍能重播。現有 SD 錯誤分類、CV 設定／掃描命令、Stop 與量測逾時策略沒有在這次變更中調整。

## 整合驗收

1. 主板先開、Pi 後開：應在開埠後收到持續廣播、送 ACK、收到 READY，再解鎖 Start。
2. Pi 先開、主板後開：確認 USB 列舉後同樣完成上述流程。
3. 主板延遲 READY：等待時 Start 必須不可用；READY 到達前不可送 APPCFG_RST 或 VRE_XSCAN_FUD。
4. 在韌體測試模式忽略第一個 ACK，或省略第一次 READY：Pi 重送 ACK 後，主板再次回 READY，流程可完成且不開始量測。
5. 主板不回 READY：8 秒後 Pi 鎖定失敗；持續 FW 不延長期限，遲到 READY 不放行。重新連線並重啟版本廣播後可恢復。
6. 分段傳送 FW／READY，或一次傳多行：只在完整行到齊後處理；有前綴／註解／錯誤版本不得放行。
7. READY 重複與 ACK 重複：不重置硬體、不重送量測；正常按 Start 後才看到 APPCFG_RST。
8. 量測中 Reset／重新宣告 FW：保留部分資料並鎖定停止狀態，不自動續測；確認停止並重連後重新握手。
9. 匯出診斷 ZIP，對照 `firmware_received`、`handshake_state`、`handshake_ack`、`handshake_ready`、`handshake_timeout`／`handshake_ignored`，以及 UART 原始 bytes；量測 metadata 的 `settings_reply.handshake` 記錄開始時的握手狀態。

以上為待實機執行的驗收步驟；本機測試使用模擬傳輸與分段資料注入，未宣稱 ESP32 已完成韌體修改或現場驗收。操作與 Log 交付方式見 [ESP32 Debug SOP](ESP32-DEBUG-SOP.md)。
