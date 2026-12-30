(function() {
  const flat = (s) => s;
  const seen = [];
  const table = { delete: (k) => k, set: (k, v) => v };
  const groups = [[() => "a", () => "b"]];
  groups.forEach((ropes, i) => {
    const str = flat(ropes[0]());
    seen.push(ropes[0]());
    for (const rope of ropes) {
      seen.push(rope());
    }
    table.delete(ropes[0]());
    table.set(ropes[0](), i);
    print(str);
  });
})();
