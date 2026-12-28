function add(a, b) {
  const result = a + b;
  return result * 2;
}
function greet(name) {
  if (name) {
    return "hello " + name;
  }
  return "hello world";
}
print(add(1, 2), greet("zelythur"));
