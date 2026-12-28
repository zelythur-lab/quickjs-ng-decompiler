# 概念 08：arrow、template、switch 怎麼認出來

## arrow function：看 prototype 旗標

函式在 bytecode 裡有一個 flags 欄位，其中一位是 has_prototype：
一般函式有 prototype，arrow function 和 method 沒有。
所以匿名函式 + 沒有 prototype = arrow。
這不只是長相問題：arrow 的 `this` 是外層的，
還原成一般函式行為會變，所以這是正確性修復。

物件裡的簡寫 method 也沒有 prototype，
要靠出現的位置分辨：在 define_field 裡的是 method，
其他地方的是 arrow。

## template literal：to_propkey 是記號

`` `hello ${name}` `` 編譯後是字串相加，
但每個插入值前面有一條 `to_propkey` 指令做字串轉換。
看到相加鏈裡有 to_propkey 標記的值，就知道這原本是 template，
把字串段和插入段拼回反引號裡。

## switch：dup + strict_eq 的形狀

switch 編譯後是：複製 subject、跟 case 值 strict_eq 比較、
不相等跳下一個 case、相等執行 body、goto 結尾。
連續 case 共用 body 時用 if_true 跳進同一個 body。
認出這個形狀，就能把 if 鏈包回 switch。
