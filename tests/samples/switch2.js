function f(n) {
  let out = "";
  switch (n) {
    case 1: out = "one"; break;
    case 2:
    case 3: out = "few"; break;
    default: out = "many";
  }
  return out;
}
print(f(2));
