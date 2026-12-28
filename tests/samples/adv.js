function makeCounter(start) {
  let count = start;
  return function () {
    count++;
    return count;
  };
}
class Animal {
  constructor(name) { this.name = name; }
  speak() { return this.name + " makes a noise"; }
}
class Dog extends Animal {
  speak() { return this.name + " barks"; }
}
async function fetchValue(x) {
  const y = await x;
  return y + 1;
}
function* gen() {
  yield 1;
  yield 2;
}
function risky(n) {
  try {
    if (n < 0) throw new Error("negative");
    return 10 / n;
  } catch (e) {
    return -1;
  } finally {
    print("done");
  }
}
const c = makeCounter(5);
print(c(), new Dog("rex").speak(), risky(-1));
