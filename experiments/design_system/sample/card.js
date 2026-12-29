// Silent test pattern. Reduced motion never requests the video itself.
const kind = innerWidth < 900 ? "tall" : "wide";
const video = document.createElement("video");
video.muted = video.loop = video.playsInline = true;
video.setAttribute("aria-label", "合成の試験映像");
video.poster = `/media/test_${kind}.webp`;
if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
  video.autoplay = true;
  for (const type of ["webm", "mp4"]) {
    const source = document.createElement("source");
    source.src = `/media/test_${kind}.${type}`;
    source.type = "video/" + type;
    video.append(source);
  }
}
document.querySelector("#media").append(video);
