function dayName(d) {
  switch (d) {
    case 0: return "sun";
    case 1: return "mon";
    default: return "other";
  }
}
print(dayName(1));
