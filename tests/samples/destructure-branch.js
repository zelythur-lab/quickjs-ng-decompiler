function elseBranch(c) {
  let a = 0, b = 0;
  if (c) {
    a = 1;
  } else {
    [a, b] = [2, 3];
  }
  return a * 10 + b;
}
function afterWhile() {
  let a = 0, b = 0, i = 0;
  while (i < 2) {
    i++;
  }
  [a, b] = [2, 3];
  return a * 10 + b + i;
}
function ternaryBranches(c) {
  let a = 0, b = 0;
  c ? ([a, b] = [1, 2]) : ([a, b] = [3, 4]);
  return a * 10 + b;
}
function afterIfElse(c) {
  let a = 0, b = 0;
  if (c) {
    a = 1;
  } else {
    a = 2;
  }
  ({ a, b } = { a: 3, b: 4 });
  return a * 10 + b;
}
print(elseBranch(1), elseBranch(0), afterWhile(),
      ternaryBranches(1), ternaryBranches(0),
      afterIfElse(1), afterIfElse(0));
