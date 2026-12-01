// Our own controls for the source player, BELOW the picture: play / pause, time, scrubber, mute.
// (The native <video controls> covered the bottom of the picture, so the slot boxes' corners there
// could not be grabbed.) The Space key still plays / pauses – see the steps' onKey – but never while
// typing in an input.
//
//   initSrcBar(media)   once
//   frameSrcBar(media)  every animation frame (main.js loop)

import { $, fmtTime } from './ui.js';

export function initSrcBar(media) {
  $('#srcPlay').addEventListener('click', () => media.toggle());
  $('#srcScrub').addEventListener('input', (e) => { media.pause(); media.seek(+e.target.value); });
  $('#srcMute').addEventListener('click', () => { media.video.muted = !media.video.muted; });
}

export function frameSrcBar(media) {
  const dur = media.duration || 0, t = media.time || 0, scrub = $('#srcScrub');
  $('#srcBar').classList.toggle('disabled', !media.ready);
  scrub.disabled = !media.ready;
  if (scrub.max !== dur.toFixed(2)) scrub.max = dur.toFixed(2);
  if (document.activeElement !== scrub) scrub.value = t.toFixed(2);
  const time = `${fmtTime(t, false)} / ${fmtTime(dur, false)}`;
  if ($('#srcTime').textContent !== time) $('#srcTime').textContent = time;
  const play = media.paused ? '▶' : '❚❚', mute = media.video.muted ? '🔇' : '🔊';
  if ($('#srcPlay').textContent !== play) $('#srcPlay').textContent = play;
  if ($('#srcMute').textContent !== mute) $('#srcMute').textContent = mute;
}
