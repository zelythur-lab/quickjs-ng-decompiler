# 概念 06：語法糖在 bytecode 裡都拆開了

## 結論

解構、spread、optional chaining、預設參數這些「語法糖」，
編譯後全部拆成基本指令的組合。還原就是認出組合的形狀，再包回去。

## 例子

- `user?.city`：複製 user、檢查是不是 null/undefined、
  是就直接給 undefined、不是才讀 `.city`。一個 `?.` 變五條指令。
- `const {name, age} = user`：先放一個 undefined 佔位、
  檢查、轉成物件、逐個讀欄位存進變數。
  來源運算式反而藏在「如果是 undefined 就執行」的分支裡。
- `{...user, level: 3}`：建空物件、`copy_data_properties`
  把 user 的欄位整批複製進去、再定義 level。
- `Math.max(...nums)`：先把 nums 展開成一個新陣列（`append`），
  再用 `apply` 呼叫。spread 呼叫在底層就是 apply。
- `function greet(who = "world", ...rest)`：函式開頭有一段序言，
  檢查 who 是不是 undefined、是就填預設值；`rest` 指令把剩下的參數打包。
  還原時要把序言認出來，搬回參數列表裡。

## 模組

import/export 不在指令流裡，在檔案開頭的模組表裡：
這個模組跟誰要什麼、提供什麼。函式本體只管執行。
export 的變數透過 var_ref 盒子跟外面共用，所以賦值是 `put_var_ref`。

## 為什麼認形狀而不是逐條翻譯？

逐條翻譯會得到行為相同但沒人看得懂的程式，
滿地都是暫時變數和檢查。反編譯的價值在把糖包回去，
讓人一眼看懂原本在寫什麼。
