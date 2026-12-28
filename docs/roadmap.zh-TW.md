# Roadmap（繁中）

結論先講：反編譯器不是一次寫完的，是五層樓，一層一層蓋。
每一層都能單獨驗證，蓋好一層才上一層。

## 第 0 層：先拿到樣本

- 用 QuickJS-NG 的 `qjsc` 把一小段 JS 編成 bytecode 檔（raw 輸出）。
- 同一段程式準備三種版本：完整版、strip source、strip debug。
  因為真實世界拿到的 bytecode 通常是 strip 過的，
  名字和行號可能不在，工具要能在資訊不全時還能工作。

## 第 1 層：解析格式（parser）

`JS_WriteObject` 寫出的是一串 bytes，裡面依序放著：

- atom 表：字串的編號表，之後都用編號指字串，省空間。
- 常數池（cpool）：數字、字串、巢狀函式等常數。
- 函式資訊：參數幾個、區域變數、closure 變數、函式名。
- 指令流：真正要執行的 bytecode 本體。

目標：把 bytes 讀成我們自己的資料結構，讀錯要能報錯而不是亂讀。

## 第 2 層：反組譯（disassembler）

- opcode 定義在 QuickJS-NG 的 `quickjs-opcode.h`，
  每個 opcode 有名字、長度、吃幾個 stack 值、吐幾個、operand 格式。
- 目標：把指令流印成人看得懂的清單，例如 `push_const 0`、`add`、`return`。
- 這一層做完，工具就已經有用：至少看得懂 bytecode 在幹嘛。

## 第 3 層：重建運算式（expression recovery）

- QuickJS 是 stack machine：指令靠一個 stack 傳值。
- 模擬 stack：看到 push 就把運算式放上去，看到 `add` 就把上面兩個
  拿下來組成 `a + b` 再放回去。
- 目標：直線程式（沒有跳躍）能還原成一行行 JS。

## 第 4 層：重建控制流程（control flow）

- `if`、迴圈、`try` 在 bytecode 裡都只是「條件成立就跳到某個位置」。
- 先切 basic block（一段沒有跳躍的直線指令），再看 block 之間怎麼跳，
  還原出 if / while / for 的形狀。

## 第 5 層：輸出與驗證

- 印出 JS 原始碼。
- 驗證方法：拿一堆測試程式，編譯 → 反編譯 → 再編譯 → 跑，
  結果要跟原程式一樣。不一樣就是 bug，寫進測試集。

## 版本里程碑

repo 先 private，v1.0 才公開。注意：公開時整個 commit 歷史一起公開，
所以私人筆記、個人背景不要進這個 repo。

- v0.1：解析器 + 反組譯器。吃 bytecode 檔，印出函式清單和指令清單。（完成）
- v0.2：直線程式還原。運算式、變數、函式呼叫、return 能變回 JS。（完成）
- v0.3：控制流程還原（if / while / for）。（完成，含 do-while、break/continue、三元、&&/||）
- v0.4：進階語法（try/closure/class/async/generator）。（完成）
- v0.5：模組 import/export、解構、spread、optional chaining、預設/rest 參數。（完成）
- v0.6：round-trip 測試集（11 個樣本）+ 修 bug（for-of、getter/static、bigint、regexp）。（完成）
- v1.0：測試集 round-trip 全過、README 有範例和安裝方式、MIT license。（收尾完成，待公開 repo 與上 pip）
