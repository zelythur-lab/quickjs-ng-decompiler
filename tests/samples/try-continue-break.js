let total = 0;
let i = 0;
while (i < 5) {
  i++;
  try {
    if (i === 3) throw 1;
    total += i;
  } catch (e) {
    total += 1000;
    continue;
  }
  total += 10;
}
i = 0;
while (i < 5) {
  i++;
  total += i;
  try {
    if (i === 3) break;
  } finally {
    total += 100;
  }
}
for (let j = 0; j < 5; j++) {
  try {
    if (j === 2) continue;
    total += j;
  } finally {
    total += 100;
  }
}
for (const x of [1, 2, 3, 4]) {
  try {
    if (x === 2) continue;
    total += x;
  } finally {
    total += 100;
  }
}
i = 0;
do {
  i++;
  try {
    if (i === 2) continue;
    total += i;
  } finally {
    total += 100;
  }
} while (i < 4);
print(total);
