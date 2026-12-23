// Reload while something runs; count down a preview and lock its confirm button when it expired.
const reload = document.querySelector("[data-reload]");
if (reload) setTimeout(() => location.reload(), Number(reload.dataset.reload) * 1000);
const clock = document.querySelector("[data-countdown]");
if (clock) {
  const end = Date.now() + Number(clock.dataset.countdown) * 1000;
  const tick = () => {
    const left = Math.max(0, Math.round((end - Date.now()) / 1000));
    clock.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (!left) document.querySelector("[data-expires]").disabled = true;
    else setTimeout(tick, 1000);
  };
  tick();
}
// A second tap must not send a form twice.
document.addEventListener("submit", (event) => {
  const button = event.target.querySelector("button");
  if (button) setTimeout(() => { button.disabled = true; }, 0);
});
// A chosen file fills its text field; nothing is uploaded before the button.
for (const input of document.querySelectorAll("input[data-into]")) {
  input.addEventListener("change", async () => {
    if (input.files[0]) document.getElementById(input.dataset.into).value = await input.files[0].text();
  });
}
