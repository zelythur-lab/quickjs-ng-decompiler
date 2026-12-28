const double = (x) => x * 2;
const nums = [1, 2, 3];
const doubled = nums.map((n) => n * 2);
const evens = nums.filter((n) => n % 2 === 0);
print(double(21), doubled.length, evens.length);
