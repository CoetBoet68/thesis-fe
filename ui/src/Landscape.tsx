// A miniature Alps travel poster. Scales from the right edge of the workspace.
const peaks = [
  [42, 159, 1],
  [75, 157, 0.7],
  [102, 149, 1.3],
  [113, 148, 0.84],
  [159, 161, 1.1],
  [200, 151, 0.91],
  [245, 147, 0.68],
  [270, 157, 0.9],
  [299, 148, 0.64],
  [346, 160, 1.5],
  [386, 179, 0.85],
  [407, 181, 0.74],
  [507, 172, 1.1],
  [518, 162, 1.3],
  [542, 168, 1.5],
  [567, 151, 1.6],
  [598, 156, 2],
  [617, 136, 2.2],
  [637, 128, 1.7],
  [651, 144, 2.4],
]
export function Landscape() {
  return (
    <svg className="landscape" viewBox="0 0 660 238" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="sky" x2="0.35" y2="1">
          <stop stopColor="#0d2350" />
          <stop offset=".54" stopColor="#295ab1" />
          <stop offset="1" stopColor="#588acf" />
        </linearGradient>
        <linearGradient id="fade">
          <stop stopColor="white" stopOpacity="0" />
          <stop offset=".43" stopColor="white" />
        </linearGradient>
        <linearGradient id="sun" x2=".2" y2="1">
          <stop stopColor="#ffea8b" />
          <stop offset="1" stopColor="#ffb430" />
        </linearGradient>
        <linearGradient id="lake" x2="0" y2="1">
          <stop stopColor="#6d9cd6" />
          <stop offset="1" stopColor="#244882" />
        </linearGradient>
        <mask id="horizon">
          <rect width="660" height="238" fill="url(#fade)" />
        </mask>
        <path id="pine" d="M0-29 -4-19 -2-19 -6-12 -3-12 -8-4 -1-5 -1 0 1 0 1-5 8-4 3-12 6-12 2-19 4-19Z" />
        <path id="spark" d="M0-4 1-1 4 0 1 1 0 4 -1 1 -4 0 -1-1Z" />
      </defs>
      <g mask="url(#horizon)">
        <path fill="url(#sky)" d="M0 0H660V238H0Z" />
        <circle cx="464" cy="106" r="115" fill="#80acff" opacity=".045" />
        <circle cx="464" cy="106" r="85" fill="#e1edff" opacity=".07" />
        <circle cx="464" cy="106" r="59" fill="url(#sun)" />
        <g fill="#fff3ba">
          {[
            [207, 49],
            [331, 31],
            [390, 58],
            [520, 36],
            [580, 74],
            [630, 22],
            [271, 71],
          ].map(([x, y]) => (
            <use key={x} href="#spark" transform={'translate(' + x + ' ' + y + ') scale(.75)'} />
          ))}
          {Array.from({ length: 42 }, (_, i) => (
            <circle
              key={i}
              cx={100 + ((i * 83) % 553)}
              cy={8 + ((i * i * 23) % 92)}
              r={i % 4 === 0 ? 1.05 : 0.65}
              opacity={i % 3 === 0 ? 0.85 : 0.5}
            />
          ))}
        </g>
        <g fill="#bdceef" opacity=".46">
          <path d="M532 73h78l-8-3h-18l-7-6h-13l-6 4h-13Z M286 84h86l-8-4h-19l-9-5h-18l-7 5h-17Z" />
          <path d="M382 99h88l-9-3h-16l-12-5h-20l-5 4h-18Z" />
        </g>
        <path
          fill="#688fcb"
          d="m55 150 175-40 26 6 54-19 33 12 39-12 27 16 24-9 19 14 29-8 22-18 17 10 69-22 71 26v114H55Z"
        />
        <path
          fill="#315eaa"
          d="m30 166 142-48 38-25 34 14 36-22 49 32 42-39 49 39 40 14 41-15 52-37 33 18 42-43 32 20v91H30Z"
        />
        <path
          fill="#85a6da"
          d="m226 118 54-33 49 32-37-15-6 4-9-9-9 10-5-3ZM327 121l44-43 49 39-26-12-11-8-3 5-9-11-8 11-2-4Z M567 116l61-62 32 20-30-10-11 20-5-8-10 15Z"
        />
        <path
          fill="#204788"
          d="m95 156 112-33 36-11 26 6 15-6 47 7 28-11 38 14 27 7 25 8 34-1 52-25 56-23 27 4 42-24v96H95Z"
        />
        <path fill="url(#lake)" d="M236 138H619V205H236Z" />
        <g fill="#ffda72">
          <path d="m405 138 95 1-16 2-72-1ZM426 143l46 1-21 2h-19Z M399 149h54l-14 2h-45ZM421 155h27l4 2h-38Z M415 160h37l-6 2h-31Z" />
        </g>
        <path
          d="M40 166 95 133 157 128 203 112 240 107 264 113 288 125 337 134 362 145 411 152 362 155 319 163 134 181Z"
          fill="#12346a"
        />
        <path d="M660 90 602 112 565 117 542 128 501 136 465 144 524 149 571 157 660 179Z" fill="#102f62" />
        <path
          fill="#0b234a"
          d="M0 123 61 133 163 130 226 153 300 145 365 165 399 178 487 171 524 156 568 136 621 117 660 103V240H24Z"
        />
        <g fill="#0a2146">
          {peaks.map(([x, y, s]) => (
            <use key={x} href="#pine" transform={'translate(' + x + ' ' + y + ') scale(' + s + ')'} />
          ))}
        </g>
        <g stroke="#0f2b56" strokeWidth="1.8" strokeLinecap="round">
          <path d="M476 80q5-1 9 2 3-5 9-6M516 59q4-1 7 2 3-4 7-5M488 65q3-1 5 1 2-3 5-4" />
        </g>
        <g transform="translate(331 23) rotate(-8 29 28)">
          <path d="M29 12V6" stroke="#ffe884" strokeWidth="3" />
          <circle cx="29" cy="4" r="3.6" fill="#fff3ac" />
          <rect x="1" y="23" width="56" height="14" rx="5" fill="#e69f31" />
          <rect x="6" y="12" width="46" height="37" rx="15" fill="#df9429" />
          <rect x="6" y="10" width="46" height="36" rx="15" fill="#ffda54" />
          <path d="M10 23q2-10 14-10h8" stroke="#fff0a6" strokeWidth="2.5" strokeLinecap="round" />
          <rect x="12" y="18" width="34" height="23" rx="9" fill="#0c2043" />
          <g stroke="#ffdf68" strokeLinecap="round">
            <path d="M22 25v4m14-4v4" strokeWidth="4" />
            <path d="M26 34q3 2.6 6 0" strokeWidth="2.2" />
          </g>
          <path d="M22 53h14m-11 5h8" stroke="#ffed9d" strokeWidth="2" strokeLinecap="round" />
        </g>
      </g>
    </svg>
  )
}
