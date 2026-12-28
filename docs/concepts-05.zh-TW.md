# 概念 05：closure、class、try 在 bytecode 裡長什麼樣

## closure：被借走的變數

內層函式用到外層的變數時，那個變數不能放在 stack 上就消失，
要裝進一個叫 var_ref 的盒子，內外共用同一個。
所以 `count++` 在內層函式裡是 `get_var_ref` / `put_var_ref`，
不是一般的區域變數指令。看到 var_ref，就知道這個變數被 closure 借走了。

## class：其實是組裝出來的

bytecode 裡沒有「class」這種東西，只有組裝步驟：

1. `define_class`：拿 constructor 和父類別，做出 class 和 prototype 兩個東西
2. `define_method`：把 method 一個一個裝到 prototype 上
3. constructor 裡有一段固定的 fields initializer 呼叫，是編譯器塞的樣板

還原時把這些步驟收攏，就變回 `class Dog extends Animal { ... }`。
沒寫 constructor 的 class，編譯器會生一個預設的，還原時要認出來丟掉。

## try/catch/finally：跳躍加子程式

- `catch L`：先登記「出事就跳到 L」，然後跑 try 區塊
- `nip_catch`：沒出事，註銷登記
- finally 區塊被編成一個子程式，用 `gosub` 呼叫、`ret` 返回，
  因為它要在正常、例外、return 三條路上都執行一次

所以 finally 的程式碼在 bytecode 裡只出現一份，
但還原時要把它放回 `finally { }` 裡。

## async 和 generator

`await` 和 `yield` 都是真的指令。generator 每 yield 一次，
後面跟著「如果對方要求結束就 return」的檢查，那是編譯器樣板，
還原時要認出來收掉，只留 `yield 值;`。
