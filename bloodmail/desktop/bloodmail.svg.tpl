<svg xmlns:xlink="http://www.w3.org/1999/xlink" xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <title>BloodMail</title>
  <defs>
    <linearGradient id="cover" x2="1" y2="1">
      <stop stop-color="{{ icon_main }}"/>
      <stop offset="1" stop-color="{{ icon_main_end }}"/>
    </linearGradient>
    <path id="envelope" d="M78 102H434Q470 102 470 138V374Q470 410 434 410H78Q42 410 42 374V138Q42 102 78 102Z"/>
    <path id="drop" d="M256 224C237 259 194 288 194 322A62 62 0 0 0 318 322C318 288 275 259 256 224Z"/>
  </defs>
  <use xlink:href="#envelope" y="18" fill="{{ icon_shadow }}"/>
  <use xlink:href="#envelope" y="9" fill="{{ icon_edge }}"/>
  <use xlink:href="#envelope" fill="{{ icon_paper }}"/>
  <path d="M48 137L238 281Q256 295 274 281L464 137" fill="none" stroke="{{ icon_shadow }}" stroke-width="17" stroke-linecap="round" stroke-linejoin="round" opacity=".25"/>
  <path d="M47 134Q52 102 78 102H434Q460 102 465 134L274 265Q256 279 238 265Z" fill="url(#cover)"/>
  <use xlink:href="#drop" y="7" fill="{{ icon_shadow }}" opacity=".25"/>
  <use xlink:href="#drop" fill="{{ icon_red }}"/>
  <path d="M214 321Q214 345 235 352" fill="none" stroke="{{ icon_paper }}" stroke-linecap="round" stroke-width="13"/>
</svg>
