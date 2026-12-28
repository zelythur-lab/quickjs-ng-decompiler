const items = ["a", "b", "c"];
let out = "";
for (const item of items) {
  out += item;
}
const obj = { x: 1, y: 2 };
for (const key in obj) {
  out += key;
}
print(out);
