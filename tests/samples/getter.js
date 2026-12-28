class Circle {
  constructor(r) { this.r = r; }
  get area() { return 3.14 * this.r * this.r; }
  static unit() { return new Circle(1); }
}
print(Circle.unit().area);
