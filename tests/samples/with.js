function test_with(o) {
  var x = "local";
  with (o) {
    x = x + 1;
    y(x);
    var f = function () {
      return x;
    };
    f();
  }
  return x;
}

function test_eval_scope() {
  var tab = [];
  for (let i = 0; i < 3; i++) {
    eval("tab.push(function () { return i; })");
  }
  return tab;
}

function test_strict_this() {
  "use strict";
  return this;
}
