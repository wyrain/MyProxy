const cards = Array.from(document.querySelectorAll(".film"));
const filters = document.querySelector(".filters");
const results = document.getElementById("results");
const dialog = document.querySelector(".player");
const video = document.getElementById("player-video");
const title = document.getElementById("player-title");
const note = document.getElementById("player-note");
const place = document.getElementById("player-place");
const source = document.getElementById("player-source");
const secondary = document.getElementById("player-secondary");
const error = document.getElementById("player-error");
const file = document.getElementById("player-file");
let activeCard;

filters.hidden = false;
filters.addEventListener("click", (event) => {
  const button = event.target.closest("[data-filter]");
  if (!button) return;
  const group = button.dataset.filter;
  for (const candidate of filters.querySelectorAll("button")) {
    candidate.setAttribute("aria-pressed", String(candidate === button));
  }
  for (const card of cards) card.hidden = group !== "all" && card.dataset.category !== group;
  results.textContent = `共 ${cards.filter((card) => !card.hidden).length} 部影片`;
});

function setFilmInAddress(id) {
  if (location.protocol === "file:") return;
  const url = new URL(location.href);
  if (id) url.searchParams.set("film", id);
  else url.searchParams.delete("film");
  history.replaceState(null, "", url);
}

function openFilm(card, play) {
  activeCard = card;
  const link = card.querySelector("a[data-play]");
  const image = card.querySelector("img");
  const duration = card.querySelector("[data-duration]").textContent;
  title.textContent = card.querySelector("h3").textContent;
  note.textContent = card.dataset.note;
  place.textContent = `${card.dataset.place} · ${duration}`;
  source.textContent = card.dataset.credit;
  source.href = card.dataset.source;
  secondary.hidden = !card.dataset.secondary;
  if (card.dataset.secondary) secondary.href = card.dataset.secondary;
  file.href = link.href;
  error.hidden = true;
  video.poster = image.src;
  video.src = link.href;
  if (!dialog.open) dialog.showModal();
  setFilmInAddress(card.id);
  if (play) video.play().catch(() => {});
}

function closeFilm(event) {
  event?.preventDefault();
  video.pause();
  video.removeAttribute("src");
  video.load();
  dialog.close();
  setFilmInAddress(null);
}

if (typeof dialog.showModal === "function") {
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a[data-play]");
    if (!link || event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const card = cards.find((item) => item.id === link.dataset.play);
    if (!card) return;
    event.preventDefault();
    openFilm(card, true);
  });
  document.getElementById("player-next").addEventListener("click", () => {
    openFilm(cards[(cards.indexOf(activeCard) + 1) % cards.length], true);
  });
  dialog.querySelector("form").addEventListener("submit", closeFilm);
  dialog.addEventListener("cancel", closeFilm);
  dialog.addEventListener("click", (event) => {
    if (event.target !== dialog) return;
    const bounds = dialog.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) closeFilm();
  });
  video.addEventListener("error", () => {
    if (dialog.open) error.hidden = false;
  });

  const initialFilm = new URL(location.href).searchParams.get("film");
  const initialCard = cards.find((card) => card.id === initialFilm);
  if (initialCard) openFilm(initialCard, false);
}
