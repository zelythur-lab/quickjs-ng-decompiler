const o = {x: 0, y: 0, rest: null};
const a = [0, 0];
let k = "y";
[o.x, o.y] = [1, 2];
[o.x = 9, a[1], o[k]] = [undefined, 3, 4];
({p: o.y, q: a[0]} = {p: 5, q: 6});
[[o.x], {r: a[1]}] = [[7], {r: 8}];
[...o.rest] = [9, 10];
({p: o.x, ...o.rest} = {p: 11, q: 12});
print(o.x, o.y, a[0], a[1], o.rest.q);
let i = 0;
while (1) {
  i++;
  if (i >= 3) break;
}
print(i);
function count() {
  let j = 0;
  for (;;) {
    j++;
    if (j > 1) break;
  }
  return j;
}
print(count());
