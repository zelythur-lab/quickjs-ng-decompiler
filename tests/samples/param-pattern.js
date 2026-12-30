var f = ({} = 1) => 1;
var g = ([] = [2]) => 2;
var h = (...[{} = 3]) => 3;
var k = (a, {} = a) => a;
function m({} = 4) { return 4; }
class C { n([] = []) { return 5; } }
print(f(), g(), h(), k(6), m(), new C().n());
