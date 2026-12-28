# 概念 07：怎麼證明還原的程式行為相同？

## 結論

看起來像不算數。用 round-trip 測試：
編譯 → 反編譯 → 再編譯 → 再反編譯，
兩次反編譯的結果要一模一樣，而且不能有「不支援」的佔位符。

## 為什麼這樣能證明？

如果還原出的程式行為不同，它編出的 bytecode 結構就會不同，
第二次反編譯的結果也會跟第一次不一樣。
兩次一樣，代表還原結果是一個「固定點」：
編譯器和反編譯器對這段程式的理解一致。

這不是數學證明（所有輸入都測不到），但配合夠多樣的樣本，
是實務上最強的檢查。樣本要故意挑難的：
switch、for-of、getter、static、bigint、regexp、遞迴、arrow function。

## 這一版抓到的 bug

測試集一擴大就抓到一串：

- `for (const item of items)` 完全沒還原（iterator 指令沒處理）
- getter 被還原成一般 method，static method 直接消失
- bigint 的 `n` 不見了，變成普通數字
- regexp 變成佔位符
- arrow function 賦值給 const 時整段消失（`set_name` 沒處理）

每個 bug 修好後都留在測試集裡，以後改壞了會立刻被抓到。
這就是測試集的價值：不是證明現在沒 bug，是保證修好的 bug 不會回來。
