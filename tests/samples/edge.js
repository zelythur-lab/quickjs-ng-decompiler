const user = { name: "zelythur", age: 15, city: "Taipei" };
const { name, age } = user;
const [first, second] = [10, 20];
const merged = { ...user, level: 3 };
const copy = [...[1, 2], 3];
const city = user?.city;
const missing = user?.address?.zip;
const msg = `hello ${name}, age ${age}`;
function greet(who = "world", ...rest) {
  return who + rest.length;
}
const nums = [1, 2, 3];
const total = Math.max(...nums);
print(name, first, merged.level, copy.length, city, missing, msg, greet(), total);
