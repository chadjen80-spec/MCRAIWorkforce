// One-shot speech helpers for the assistant page (browser Web Speech API).
// Recognition audio is processed by the browser vendor's speech service; synthesis uses the
// voices installed in the browser/OS. Neither goes through MCR servers.

interface RecognitionResult {
  isFinal: boolean;
  0: { transcript: string };
}
interface RecognitionEvent {
  resultIndex: number;
  results: ArrayLike<RecognitionResult>;
}
interface Recognition {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((e: RecognitionEvent) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop?(): void;
  abort(): void;
}
type RecognitionCtor = new () => Recognition;

export interface HeldListening {
  /** Released: stop listening and resolve `result` with what was heard. */
  stop(): void;
  /** Cancelled: resolve nothing (rejects with "aborted"). */
  cancel(): void;
  result: Promise<string>;
}

/**
 * Push-to-talk: listen while a button is held. Keeps listening through pauses; `stop()` on release finishes the
 * utterance. Rejects with VoiceError like listenOnce.
 */
export function listenWhileHeld(lang: string, opts: { onInterim?: (text: string) => void } = {}): HeldListening {
  const Ctor = recognitionCtor();
  if (!Ctor) {
    return { stop: () => {}, cancel: () => {}, result: Promise.reject(new VoiceError("unsupported")) };
  }
  const rec = new Ctor();
  rec.lang = lang;
  rec.continuous = true;
  rec.interimResults = true;
  let finalText = "";
  let interim = "";
  let error: VoiceErrorCode | null = null;
  let cancelled = false;
  const result = new Promise<string>((resolve, reject) => {
    rec.onresult = (e) => {
      interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += (finalText ? " " : "") + r[0].transcript.trim();
        else interim += r[0].transcript;
      }
      opts.onInterim?.((finalText + " " + interim).trim());
    };
    rec.onerror = (e) => {
      if (error) return;
      if (e.error === "not-allowed" || e.error === "service-not-allowed") error = "denied";
      else if (e.error === "audio-capture") error = "no-microphone";
      else if (e.error === "network") error = "network";
      else if (e.error === "no-speech") error = "no-speech";
      else if (e.error === "aborted") error = "aborted";
      else error = "failed";
    };
    rec.onend = () => {
      const text = (finalText + " " + interim).trim(); // a release can come before the last words turn final
      if (cancelled) reject(new VoiceError("aborted"));
      else if (text) resolve(text);
      else reject(new VoiceError(error ?? "no-speech"));
    };
    try {
      rec.start();
    } catch {
      reject(new VoiceError("failed"));
    }
  });
  return {
    stop: () => (rec.stop ? rec.stop() : rec.abort()),
    cancel: () => {
      cancelled = true;
      rec.abort();
    },
    result,
  };
}

export type VoiceErrorCode = "unsupported" | "denied" | "no-microphone" | "network" | "no-speech" | "failed" | "aborted";

export class VoiceError extends Error {
  constructor(public code: VoiceErrorCode) {
    super(code);
  }
}

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

export function canListen(): boolean {
  return recognitionCtor() !== null;
}

export function canSpeak(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

/** Listen for one utterance and resolve with its text. Rejects with VoiceError. */
export function listenOnce(lang: string, opts: { onInterim?: (text: string) => void; signal?: AbortSignal } = {}): Promise<string> {
  return new Promise((resolve, reject) => {
    const Ctor = recognitionCtor();
    if (!Ctor) return reject(new VoiceError("unsupported"));
    if (opts.signal?.aborted) return reject(new VoiceError("aborted"));
    const rec = new Ctor();
    rec.lang = lang;
    rec.continuous = false;
    rec.interimResults = true;
    let finalText = "";
    let error: VoiceErrorCode | null = null;
    const onAbort = () => {
      error = "aborted";
      rec.abort();
    };
    opts.signal?.addEventListener("abort", onAbort);
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) finalText += (finalText ? " " : "") + r[0].transcript.trim();
        else interim += r[0].transcript;
      }
      opts.onInterim?.((finalText + " " + interim).trim());
    };
    rec.onerror = (e) => {
      if (error) return;
      if (e.error === "not-allowed" || e.error === "service-not-allowed") error = "denied";
      else if (e.error === "audio-capture") error = "no-microphone";
      else if (e.error === "network") error = "network";
      else if (e.error === "no-speech") error = "no-speech";
      else if (e.error === "aborted") error = "aborted";
      else error = "failed";
    };
    rec.onend = () => {
      opts.signal?.removeEventListener("abort", onAbort);
      if (finalText) resolve(finalText);
      else reject(new VoiceError(error ?? "no-speech"));
    };
    try {
      rec.start();
    } catch {
      opts.signal?.removeEventListener("abort", onAbort);
      reject(new VoiceError("failed"));
    }
  });
}

// Voice choice: the assistant is a young woman, so prefer a female voice for the language.
// Which voices exist depends on the browser and OS (e.g. Edge offers the female Thai voice
// "Premwadee"; Chrome on Windows only has the male "Pattara"). When only a male or unknown
// voice is available, the pitch is raised so it still sounds light.
const FEMALE = /premwadee|achara|kanya|narisa|female|woman|aria|jenny|zira|samantha|sonia|libby|michelle|ana|emma|ava|google us english|google uk english female/i;
const MALE = /pattara|niwat|male|david|mark|guy|ryan|george|james|daniel|google uk english male/i;

function loadVoices(): Promise<SpeechSynthesisVoice[]> {
  const synth = window.speechSynthesis;
  const now = synth.getVoices();
  if (now.length) return Promise.resolve(now);
  return new Promise((resolve) => {
    const done = () => resolve(synth.getVoices());
    synth.addEventListener("voiceschanged", done, { once: true });
    setTimeout(done, 1200); // some browsers never fire the event
  });
}

export function pickVoice(voices: SpeechSynthesisVoice[], lang: string): { voice: SpeechSynthesisVoice | null; pitch: number; rate: number } {
  const prefix = lang.slice(0, 2).toLowerCase();
  const inLang = voices.filter((v) => v.lang.toLowerCase().replace("_", "-").startsWith(prefix));
  const natural = (v: SpeechSynthesisVoice) => /natural|online|neural/i.test(v.name);
  const female = inLang.filter((v) => FEMALE.test(v.name));
  const best = female.find(natural) ?? female[0];
  if (best) return { voice: best, pitch: 1.3, rate: 1.05 };
  const neutral = inLang.find((v) => !MALE.test(v.name));
  if (neutral) return { voice: neutral, pitch: 1.5, rate: 1.05 };
  // Only a male voice (or none) for this language: lift the pitch as far as stays intelligible.
  return { voice: inLang[0] ?? null, pitch: 1.9, rate: 1.08 };
}

/**
 * Speak text aloud. Resolves when speech ends. Without speech synthesis (or if it fails) it
 * resolves after a reading pause so the caption stays on screen long enough.
 */
function browserSpeak(text: string, lang: string, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal?.aborted) return resolve();
    const readingPause = Math.min(6000, 900 + text.length * 45);
    let done = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      resolve();
    };
    const onAbort = () => {
      if (canSpeak()) window.speechSynthesis.cancel();
      finish();
    };
    signal?.addEventListener("abort", onAbort);
    if (!canSpeak()) {
      timer = setTimeout(finish, readingPause);
      return;
    }
    const synth = window.speechSynthesis;
    synth.cancel();
    // Safety net: some browsers never fire onend for certain voices.
    timer = setTimeout(finish, readingPause + 14000);
    void loadVoices().then((voices) => {
      if (done) return;
      const choice = pickVoice(voices, lang);
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = lang;
      if (choice.voice) utter.voice = choice.voice;
      utter.pitch = choice.pitch;
      utter.rate = choice.rate;
      utter.onend = finish;
      utter.onerror = () => {
        // e.g. autoplay policy or no voice for this language: fall back to a reading pause
        clearTimeout(timer);
        timer = setTimeout(finish, readingPause);
      };
      synth.speak(utter);
    });
  });
}

// --- cloud voice ---------------------------------------------------------------------------
// When the backend has a speech provider configured, the assistant uses it so every browser
// gets the same female voice. If it is not configured (409), over budget (402) or fails, we
// fall back to the browser voice and stop asking for a few minutes.
let cloudOffUntil = 0;

// The speech provider only answers once the whole clip is made, and that takes about as long as the clip is to
// say: a full reply in one request kept Mira silent for seconds. So the reply is spoken in pieces: a short first
// piece (its audio is back in well under a second), and each next piece is fetched while the one before plays.
const FIRST_PIECE = 80;
const PIECE = 260;

/** Splits text into pieces to synthesize one by one: a short first piece, then sentence-sized ones. */
export function speechChunks(text: string, firstMax = FIRST_PIECE, max = PIECE): string[] {
  // Pieces break at spaces (Thai separates clauses and sentences with a space, English words too).
  const words = text.split(/\s+/).filter(Boolean);
  const chunks: string[] = [];
  let current = "";
  const limit = () => (chunks.length === 0 ? firstMax : max);
  const flush = () => {
    if (current) chunks.push(current);
    current = "";
  };
  for (let word of words) {
    if (current && current.length + 1 + word.length > limit()) flush();
    // A run with no spaces longer than a piece (long Thai text) is cut at the limit.
    for (let n = limit(); !current && word.length > n; n = limit()) {
      chunks.push(word.slice(0, n));
      word = word.slice(n);
    }
    if (!word) continue;
    current = current ? `${current} ${word}` : word;
    // End the first piece at its first sentence end once it has a few words, so speech starts sooner.
    if (chunks.length === 0 && current.length >= 20 && /[.!?…]$/.test(current)) flush();
  }
  flush();
  return chunks;
}

/** One piece of cloud speech, ready to play (possibly still arriving). */
interface Clip {
  audio: HTMLAudioElement;
  url: string;
}

const STREAM_TYPE = "audio/mpeg";
function canStream(): boolean {
  return typeof MediaSource !== "undefined" && MediaSource.isTypeSupported(STREAM_TYPE);
}

/**
 * Feed the response into a MediaSource as it arrives, so playback can start on the first bytes. The audio
 * element ends normally once the stream is done (or cut short).
 */
function streamInto(body: ReadableStream<Uint8Array<ArrayBuffer>>): string {
  const source = new MediaSource();
  const url = URL.createObjectURL(source);
  source.addEventListener(
    "sourceopen",
    () => {
      const buffer = source.addSourceBuffer(STREAM_TYPE);
      const reader = body.getReader();
      const appended = () => new Promise<void>((resolve) => buffer.addEventListener("updateend", () => resolve(), { once: true }));
      void (async () => {
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            if (!value?.byteLength) continue;
            const wait = appended();
            buffer.appendBuffer(value);
            await wait;
          }
        } catch {
          // cancelled or cut short: play what arrived
        }
        try {
          if (source.readyState === "open") source.endOfStream();
        } catch {
          // already closed
        }
      })();
    },
    { once: true },
  );
  return url;
}

/** Ask for one piece of cloud speech. Null when the cloud voice is off, failed or the request was cancelled. */
async function fetchSpeech(text: string, lang: string, signal?: AbortSignal): Promise<Clip | null> {
  try {
    const res = await fetch("/api/proxy/v1/assistant/speech", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text: text.slice(0, 600), language: lang.toLowerCase().startsWith("th") ? "th" : "en" }),
      signal,
    });
    if (!res.ok) {
      if (res.status === 409 || res.status === 402 || res.status === 429) cloudOffUntil = Date.now() + 5 * 60_000;
      return null;
    }
    let url: string;
    if (res.body && canStream()) {
      url = streamInto(res.body);
    } else {
      const blob = await res.blob(); // no MediaSource for MP3 here (e.g. iOS Safari): wait for the whole clip
      if (!blob.size) return null;
      url = URL.createObjectURL(blob);
    }
    return { audio: new Audio(url), url };
  } catch {
    return null;
  }
}

async function playClip({ audio, url }: Clip, signal?: AbortSignal): Promise<boolean> {
  try {
    await measureLevel(audio);
    await new Promise<void>((resolve, reject) => {
      audio.onended = () => resolve();
      audio.onerror = () => reject(new Error("audio"));
      signal?.addEventListener(
        "abort",
        () => {
          audio.pause();
          resolve();
        },
        { once: true },
      );
      audio.play().catch(reject); // e.g. autoplay blocked: fall back to the browser voice
    });
    return true;
  } catch {
    return false;
  } finally {
    stopLevel();
    URL.revokeObjectURL(url);
  }
}

/**
 * Speak with the cloud voice, piece by piece. Returns how many of `chunks` were spoken: fewer than all when the
 * cloud voice is unavailable or failed part-way, so the caller can say the rest with the browser voice.
 */
async function cloudSpeak(chunks: string[], lang: string, signal?: AbortSignal): Promise<number> {
  if (Date.now() < cloudOffUntil || typeof Audio === "undefined" || !chunks.length) return 0;
  let next: Promise<Clip | null> = fetchSpeech(chunks[0], lang, signal);
  for (let i = 0; i < chunks.length; i++) {
    const clip = await next;
    if (!clip || signal?.aborted) {
      if (clip) URL.revokeObjectURL(clip.url);
      return i;
    }
    if (i + 1 < chunks.length) next = fetchSpeech(chunks[i + 1], lang, signal); // made while this one plays
    if (!(await playClip(clip, signal))) {
      void next.then((c) => c && URL.revokeObjectURL(c.url));
      return i;
    }
    if (signal?.aborted) return chunks.length;
  }
  return chunks.length;
}

// --- voice loudness, for Mira's mouth ------------------------------------------------------------
// While the cloud voice plays, an analyser measures how loud it is right now, so the avatar's mouth follows the
// real sound. The audio is routed through Web Audio only when the audio context is already allowed to run: routing
// through a suspended context would mute Mira, so in that case (and for the browser voice) no level is reported and
// the avatar uses a talking rhythm instead.
let audioCtx: AudioContext | null = null;
let analyser: AnalyserNode | null = null;
let levelSource: MediaElementAudioSourceNode | null = null;
let samples: Uint8Array<ArrayBuffer> | null = null;

async function measureLevel(audio: HTMLAudioElement): Promise<void> {
  try {
    const AC = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AC) return;
    audioCtx ??= new AC();
    if (audioCtx.state !== "running") {
      await Promise.race([audioCtx.resume().catch(() => {}), new Promise((r) => setTimeout(r, 150))]);
    }
    if (audioCtx.state !== "running") return;
    levelSource = audioCtx.createMediaElementSource(audio);
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 512;
    samples = new Uint8Array(new ArrayBuffer(analyser.fftSize));
    levelSource.connect(analyser);
    analyser.connect(audioCtx.destination);
  } catch {
    stopLevel();
  }
}

function stopLevel(): void {
  try {
    levelSource?.disconnect();
    analyser?.disconnect();
  } catch {
    // already disconnected
  }
  levelSource = null;
  analyser = null;
}

/** How loud Mira's voice is right now (0..1), or null when it cannot be measured. */
export function speechLevel(): number | null {
  if (!analyser || !samples) return null;
  analyser.getByteTimeDomainData(samples);
  let sum = 0;
  for (const v of samples) sum += ((v - 128) / 128) ** 2;
  const rms = Math.sqrt(sum / samples.length);
  return Math.max(0, Math.min(1, (rms - 0.015) * 6));
}

/** Speak text aloud: cloud voice when available, otherwise the browser voice. Resolves when speech ends. */
export async function speak(text: string, lang: string, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) return;
  const chunks = speechChunks(text.slice(0, 2400));
  const spoken = await cloudSpeak(chunks, lang, signal);
  if (signal?.aborted || spoken >= chunks.length) return;
  await browserSpeak(spoken ? chunks.slice(spoken).join(" ") : text, lang, signal);
}
