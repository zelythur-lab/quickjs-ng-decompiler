let i = 0;
let total = 0;
while (i < 5) {
  i++;
  try {
    if (i === 3) continue;
    total += i;
  } finally {
    total += 100;
  }
}
print(total);
