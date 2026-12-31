# 使用說明

## 這是什麼

quickjs-ng-decompiler 把 QuickJS-NG 編譯出的 bytecode 還原成
看得懂的 JavaScript。原版 QuickJS 有 JARONA 在做，
但它明說不支援 QuickJS-NG，這個專案補這個空缺。

## 安裝

需要 Python 3.10 以上，沒有其他依賴。

```sh
pip install git+https://github.com/zelythur-lab/quickjs-ng-decompiler
```

## 用法

先用 QuickJS-NG 的 qjsc 把 JS 編成 bytecode（`-s -s` 是把
原始碼和 debug 資訊剝掉，模擬你拿到別人編譯檔的情況）：

```sh
qjsc -b -s -s -o app.qbc app.js
```

反組譯（看函式、常數、每一條指令）：

```sh
qngdec app.qbc
```

還原成 JavaScript：

```sh
qngdec -d app.qbc
```

還原結果寫進檔案（`-o`／`--output`）：

```sh
qngdec -d -o app.recovered.js app.qbc
```

也可以從 stdin 讀 bytecode（檔名給 `-`），例如接管線：

```sh
cat app.qbc | qngdec -d -
```

看版本：

```sh
qngdec --version
```

空檔、壞檔或不存在的檔案會印友善的 `error:` 訊息並以非零
狀態結束，不會噴 traceback。

## 還原品質

目標是**行為相同**，不是跟原檔一字不差。註解在 bytecode 裡
不存在，`x += 2` 會還原成 `x = x + 2`，這類寫法差異無法避免。
支援的語法清單見 README 的 What it recovers。

## 相容性

對 QuickJS-NG 0.19 的 bytecode（BC_VERSION 30）開發。
解析時會驗證 checksum 並印出版本號；其他版本的 bytecode
可能解析失敗或還原不完整。

## 驗證方式

`tests/samples/` 的每個樣本都跑 round-trip：
編譯 → 反編譯 → 再編譯 → 再反編譯，兩次還原結果必須相同，
且不能有 unsupported 佔位符。

```sh
QJSC=/path/to/qjsc python3 tools/roundtrip.py
PYTHONPATH=src python3 -m unittest discover -s tests
```

## 學原理

docs/ 裡 concepts-01 到 concepts-08 是每一步的概念筆記，
從 bytecode 是什麼開始，一路講到 arrow、template、switch
怎麼認出來。
