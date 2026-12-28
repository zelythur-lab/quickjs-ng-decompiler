const re = /^[a-z]+$/;
const big = 12345678901234567890n;
const m = new Map();
m.set("k", 42);
const s = new Set([1, 2, 2, 3]);
print(re.test("abc"), big + 1n, m.get("k"), s.size);
