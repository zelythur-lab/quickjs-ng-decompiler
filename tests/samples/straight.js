var total = 0;
let name = "zelythur";
const PI = 3.14;
function area(r) {
  const a = PI * r * r;
  total = total + a;
  return a;
}
const user = { name: name, age: 15 };
const arr = [1, 2, 3];
print(user.name, arr[1], area(2), -total, !false, typeof name, name.length);
let x = 1;
x += 2;
x++;
