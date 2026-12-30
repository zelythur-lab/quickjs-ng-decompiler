let counter = 0;
function onMessage(e) {
  switch (e.type) {
    case "num":
      counter++;
      if (counter == 10) {
        print("ten");
      }
      break;
    case "fall":
      print("falling");
    case "done":
      print("done");
      break;
    default:
      print("other");
  }
}
onMessage({ type: "num" });
