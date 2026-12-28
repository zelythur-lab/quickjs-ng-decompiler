function classify(n) {
  if (n > 0) {
    return "positive";
  } else if (n < 0) {
    return "negative";
  }
  return "zero";
}
function sumTo(limit) {
  let total = 0;
  for (let i = 1; i <= limit; i++) {
    if (i === 3) continue;
    if (i > 10) break;
    total += i;
  }
  let j = 0;
  while (j < 3) {
    total += j;
    j++;
  }
  return total;
}
const label = sumTo(5) > 10 ? "big" : "small";
const ready = label && true;
print(classify(-1), label, ready);
