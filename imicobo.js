/* imicobo.js — shared across Karaoke Game, YouTube Karaoke and Studio.
   Global sign-in/account (one account via the shared session cookie),
   ad-free status, banner, between-songs video ad, and the $5/year checkout.

   On any page: include <script src="/imicobo.js"></script>.
   - Add an element with id="imTop" where the account button should mount
     (omit it to keep a page's own sign-in button, e.g. YouTube karaoke).
   - Call IM.mountBanner(el) to place a banner.
   - Call IM.songFinished() when a song ends (every Nth shows the ad). */
window.IM = (function () {
  // ===== CONFIG ======================================================
  const AD_VIDEOS      = [];    // e.g. ["/ads/promo1.mp4"] — else a house card shows
  const SONGS_PER_AD   = 4;
  const AD_SECONDS     = 5;
  const YEAR_PRICE     = "$5/year";
  // ===================================================================

  const $ = s => document.querySelector(s);
  let me = { entitled:false }, adFree = false, gReady = false, authMode = "signin", adTimer = null;
  let plays = (() => { try { return +(localStorage.getItem("im.plays")||0); } catch(_) { return 0; } })();

  function nowSec(){ return Date.now()/1000; }
  function toast(t){ let el=$("#imToast"); if(!el){ el=document.createElement("div"); el.id="imToast"; document.body.appendChild(el); }
    el.textContent=t; el.classList.add("show"); clearTimeout(el._t); el._t=setTimeout(()=>el.classList.remove("show"),3200); }

  /* ---------- styles + modal DOM (injected once) ---------- */
  function injectCSS(){
    if(document.getElementById("im-css")) return;
    const s=document.createElement("style"); s.id="im-css"; s.textContent=`
    :root{--im-accent:#5eead4;--im-bg:#0a0c10;--im-panel:#141922;--im-panel2:#1b2230;--im-line:#2a3340;--im-ink:#e8eef5;--im-dim:#8593a5}
    .im-btn{background:rgba(255,255,255,.08);border:1px solid var(--im-line);color:var(--im-ink);border-radius:7px;padding:4px 9px;font:600 11px inherit;cursor:pointer;line-height:1.3}
    .im-btn.pro{border-color:var(--im-accent);color:var(--im-accent)}
    .im-modal{position:fixed;inset:0;z-index:600;display:none;align-items:center;justify-content:center;background:rgba(3,5,8,.82);backdrop-filter:blur(3px);padding:16px}
    .im-modal.show{display:flex}
    .im-card{background:var(--im-panel);border:1px solid var(--im-line);border-radius:18px;padding:24px 22px;max-width:380px;width:100%;color:var(--im-ink);text-align:center;position:relative}
    .im-card h3{margin:0 0 4px;font-size:21px}.im-card p.sub{color:var(--im-dim);font-size:14px;margin:0 0 16px}
    .im-in{width:100%;background:#0a0d12;color:var(--im-ink);border:1px solid var(--im-line);border-radius:11px;padding:12px;font:15px inherit;margin:6px 0}
    .im-go{width:100%;margin-top:10px;background:var(--im-accent);color:#06231f;border:none;border-radius:12px;padding:13px;font:700 15px inherit;cursor:pointer}
    .im-go:disabled{opacity:.5}
    .im-gbtn{display:flex;justify-content:center;margin:4px 0 12px;min-height:40px}
    .im-or{color:var(--im-dim);font-size:11px;letter-spacing:2px;text-transform:uppercase;margin:12px 0}
    .im-links{display:flex;justify-content:space-between;margin-top:12px;font-size:13px}
    .im-links a{color:var(--im-accent);text-decoration:none;cursor:pointer}
    .im-close{background:none;border:none;color:var(--im-dim);font-size:14px;margin-top:14px;cursor:pointer}
    .im-danger{background:none;border:1px solid var(--im-line);color:#f87171;border-radius:10px;padding:9px;width:100%;margin-top:8px;cursor:pointer}
    .im-msg{font-size:13px;margin-top:10px;display:none}.im-msg.err{color:#fbbf24;display:block}.im-msg.ok{color:#4ade80;display:block}
    .im-row{display:flex;justify-content:space-between;font-size:14px;padding:6px 0;border-bottom:1px solid var(--im-line)}
    .im-row b{color:var(--im-dim);font-weight:600}
    .im-consent{display:flex;gap:8px;align-items:flex-start;text-align:left;font-size:12px;color:var(--im-dim);margin-top:10px}
    #imToast{position:fixed;left:50%;bottom:26px;transform:translateX(-50%);z-index:700;background:#111826;border:1px solid var(--im-line);color:var(--im-ink);padding:11px 18px;border-radius:999px;font-size:14px;opacity:0;transition:.2s;pointer-events:none}
    #imToast.show{opacity:1}
    html.adfree .ad-banner, html.adfree #imAd{display:none !important}
    .ad-banner{margin:16px auto;min-height:60px;display:flex;align-items:center;justify-content:center;max-width:760px}
    .house-ad{width:100%;border:1px dashed var(--im-line);border-radius:12px;padding:14px;text-align:center;color:var(--im-dim);font-size:14px;background:var(--im-panel)}
    .house-ad a{color:var(--im-accent);text-decoration:none;font-weight:700;cursor:pointer}
    #imAd{position:fixed;inset:0;z-index:650;display:none;flex-direction:column;align-items:center;justify-content:center;gap:16px;background:rgba(0,0,0,.93);padding:20px}
    #imAd.show{display:flex}
    #imAd .lbl{position:absolute;top:16px;left:18px;color:var(--im-dim);font-size:11px;letter-spacing:2px;text-transform:uppercase}
    #imAd .media{max-width:min(92vw,640px);width:100%;border-radius:14px;overflow:hidden;background:#111;display:flex;align-items:center;justify-content:center;min-height:220px}
    #imAd video{width:100%;display:block}
    #imAd .house{padding:46px 22px;text-align:center;color:#e7eef6}#imAd .house .big{font-size:40px;margin-bottom:10px}
    #imAd .arow{display:flex;gap:10px;flex-wrap:wrap;justify-content:center}
    #imAd .rm{background:var(--im-accent);color:#06231f;font-weight:800;border:none;border-radius:12px;padding:12px 18px;cursor:pointer}
    #imAd .cl{background:rgba(255,255,255,.12);color:#fff;border:1px solid rgba(255,255,255,.28);border-radius:12px;padding:12px 18px;cursor:pointer}
    #imAd .cl:disabled{opacity:.45;cursor:default}`;
    document.head.appendChild(s);
  }
  function injectDOM(){
    if(document.getElementById("imAuth")) return;
    const d=document.createElement("div"); d.innerHTML=`
    <div class="im-modal" id="imAuth"><div class="im-card">
      <h3 id="imAuthTitle">Sign in</h3><p class="sub" id="imAuthSub">One account for the game, YouTube karaoke and Studio.</p>
      <div class="im-gbtn" id="imGbtn"></div><div class="im-or">or</div>
      <input class="im-in" id="imEmail" type="email" placeholder="you@email.com" autocomplete="email">
      <input class="im-in" id="imPass" type="password" placeholder="Password" autocomplete="current-password">
      <label class="im-consent"><input type="checkbox" id="imConsent"><span>Email me occasional product updates (optional).</span></label>
      <button class="im-go" id="imGo">Sign in</button>
      <div class="im-msg" id="imMsg"></div>
      <div class="im-links"><a id="imToggle">New here? Create an account</a><a id="imForgot">Forgot password?</a></div>
      <button class="im-close" id="imAuthClose">Cancel</button>
    </div></div>
    <div class="im-modal" id="imAccount"><div class="im-card">
      <h3>Your account</h3><p class="sub" id="imAcctEmail">—</p>
      <div class="im-row"><b>Ad-free</b><span id="imAcctStatus">—</span></div>
      <div class="im-row"><b>Plan</b><span id="imAcctPlan">—</span></div>
      <div class="im-row"><b>Renews / ends</b><span id="imAcctUntil">—</span></div>
      <button class="im-go" id="imAcctBuy" style="margin-top:16px">Go ad-free — ${YEAR_PRICE}</button>
      <button class="im-go" id="imAcctSetPw" style="display:none;margin-top:10px">Set a password</button>
      <button class="im-danger" id="imSignout">Sign out</button>
      <button class="im-close" id="imAcctClose">Done</button>
    </div></div>
    <div class="im-modal" id="imSetPw"><div class="im-card">
      <h3>Set a password</h3>
      <p class="sub" id="imSpwSub">Set a password so you can sign in anywhere.</p>
      <div class="im-row"><b>Email</b><span id="imSpwEmail">—</span></div>
      <input class="im-in" id="imSpwPass" type="password" placeholder="New password (8+ characters)" autocomplete="new-password">
      <button class="im-go" id="imSpwGo">Save password</button>
      <div class="im-msg" id="imSpwMsg"></div>
      <button class="im-close" id="imSpwClose">Skip for now</button>
    </div></div>
    <div id="imAd"><div class="lbl">Ad</div><div class="media" id="imAdMedia"></div>
      <div class="arow"><button class="rm" id="imAdRemove">✕ Remove ads — ${YEAR_PRICE}</button>
      <button class="cl" id="imAdClose" disabled>Close (<span id="imAdCount">5</span>)</button></div></div>`;
    document.body.appendChild(d);
    // wire
    $("#imGo").onclick=authSubmit; $("#imToggle").onclick=authToggle; $("#imForgot").onclick=authForgot;
    $("#imAuthClose").onclick=()=>$("#imAuth").classList.remove("show");
    $("#imAcctClose").onclick=()=>$("#imAccount").classList.remove("show");
    $("#imAcctBuy").onclick=buyYear; $("#imSignout").onclick=signout;
    $("#imAdRemove").onclick=buyYear; $("#imAdClose").onclick=closeAd;
    $("#imSpwGo").onclick=setPwSubmit; $("#imSpwClose").onclick=()=>$("#imSetPw").classList.remove("show");
    $("#imAcctSetPw").onclick=()=>{ $("#imAccount").classList.remove("show"); openSetPassword(false); };
  }

  /* ---------- account button (only where #imTop exists) ---------- */
  function renderButton(){
    const mt=document.getElementById("imTop"); if(!mt) return;
    let b=document.getElementById("imAcctBtn");
    if(!b){ b=document.createElement("button"); b.id="imAcctBtn"; b.className="im-btn"; mt.appendChild(b); }
    if(me.email){ b.textContent="👤 Account"; b.classList.add("pro"); b.onclick=openAccount; b.title=me.email; }
    else { b.textContent="Sign in"; b.classList.remove("pro"); b.onclick=openAuth; b.title=""; }
  }

  /* ---------- /api/me ---------- */
  async function refresh(){
    try{ me=await (await fetch("/api/me",{credentials:"same-origin"})).json(); }catch(_){ me={entitled:false}; }
    adFree = !!me.entitled && (!me.until || me.until>nowSec());
    document.documentElement.classList.toggle("adfree", adFree);
    renderButton();   // Google sign-in is loaded lazily (only when the Sign-in dialog opens)
    return me;
  }
  function isAdFree(){ return adFree; }

  /* ---------- Google sign-in ---------- */
  function loadGIS(){ if(document.getElementById("im-gis")||window.google&&google.accounts) return;
    const s=document.createElement("script"); s.id="im-gis"; s.src="https://accounts.google.com/gsi/client"; s.async=true; document.head.appendChild(s); }
  function initGoogle(tries){
    if(gReady||!me.google_client_id) return;
    if(!(window.google&&google.accounts&&google.accounts.id)){ if((tries||0)<40) return void setTimeout(()=>initGoogle((tries||0)+1),150); return; }
    try{ google.accounts.id.initialize({client_id:me.google_client_id,callback:onCred,auto_select:false});
      const el=$("#imGbtn"); if(el){ el.innerHTML=""; google.accounts.id.renderButton(el,{theme:"filled_black",size:"large",shape:"pill",text:"continue_with",width:260}); }
      gReady=true; }catch(_){}
  }
  async function onCred(resp){ if(!resp||!resp.credential) return;
    try{ const r=await (await fetch("/api/auth/google",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({credential:resp.credential})})).json();
      if(!r.ok){ msg("Sign-in didn't work — try again.","err"); return; }
      await refresh(); $("#imAuth").classList.remove("show"); toast(adFree?"Signed in — ad-free ✓":"Signed in."); }
    catch(_){ msg("Sign-in didn't work — try again.","err"); } }

  /* ---------- email + password ---------- */
  function msg(t,cls){ const m=$("#imMsg"); if(!m) return; m.textContent=t||""; m.className="im-msg"+(cls?" "+cls:""); }
  function applyMode(){ const s=authMode==="signup";
    $("#imAuthTitle").textContent=s?"Create your account":"Sign in";
    $("#imGo").textContent=s?"Create account":"Sign in";
    $("#imToggle").textContent=s?"Have an account? Sign in":"New here? Create an account";
    $("#imForgot").style.display=s?"none":"inline"; $("#imPass").autocomplete=s?"new-password":"current-password"; }
  function authToggle(){ authMode=authMode==="signin"?"signup":"signin"; applyMode(); msg(""); }
  async function authSubmit(){
    const email=($("#imEmail").value||"").trim(), pw=$("#imPass").value||"";
    if(!email||!pw) return msg("Enter your email and password.","err");
    const consent=!!$("#imConsent").checked; $("#imGo").disabled=true; msg("Working…");
    try{ const url=authMode==="signup"?"/api/signup":"/api/login";
      const r=await (await fetch(url,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({email,password:pw,consent})})).json();
      if(r.ok&&r.needs_verify){ msg("✓ "+(r.message||"Check your inbox to confirm your email."),"ok"); }
      else if(r.ok){ await refresh(); $("#imAuth").classList.remove("show"); toast(adFree?"Signed in — ad-free ✓":"Signed in."); }
      else if(r.error==="unverified"){ msg(r.message||"Confirm your email first.","err"); }
      else { msg(r.error||"That didn't work.","err"); }
    }catch(_){ msg("Couldn't reach the server — try again.","err"); }
    $("#imGo").disabled=false;
  }
  async function authForgot(){ const email=($("#imEmail").value||"").trim(); if(!email) return msg("Type your email above first.","err");
    msg("Working…"); try{ const r=await (await fetch("/api/forgot",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({email})})).json();
      msg(r.message||"If that email has an account, we sent a reset link.","ok"); }catch(_){ msg("Couldn't reach the server.","err"); } }
  async function signout(){ try{ await fetch("/api/logout",{method:"POST",credentials:"same-origin"}); }catch(_){}
    $("#imAccount").classList.remove("show"); await refresh(); toast("Signed out."); }

  /* ---------- modals ---------- */
  function openAuth(){ if(me.email) return openAccount(); authMode="signin"; applyMode(); msg("");
    $("#imEmail").value=""; $("#imPass").value=""; $("#imAuth").classList.add("show"); loadGIS(); initGoogle(); }
  function openAccount(){ if(!me.email) return openAuth();
    $("#imAcctEmail").textContent=me.email||"—";
    $("#imAcctStatus").textContent=adFree?"Active ✓":"Not ad-free";
    $("#imAcctPlan").textContent=me.plan_label||"Free";
    $("#imAcctUntil").textContent=me.until?new Date(me.until*1000).toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"}):"—";
    $("#imAcctBuy").style.display=adFree?"none":"block";
    $("#imAcctSetPw").style.display=(me.email&&!me.has_password)?"block":"none";
    $("#imAccount").classList.add("show"); }

  /* ---------- set password (claim a passwordless / just-paid account) ---------- */
  function spwMsg(t,cls){ const m=$("#imSpwMsg"); if(!m) return; m.textContent=t||""; m.className="im-msg"+(cls?" "+cls:""); }
  function openSetPassword(welcome){ if(!me.email) return;
    $("#imSpwEmail").textContent=me.email;
    $("#imSpwSub").textContent=(welcome?"You're ad-free ✓  ":"")+"Set a password so you can sign in on any device with "+me.email+".";
    $("#imSpwPass").value=""; spwMsg(""); $("#imSetPw").classList.add("show"); }
  async function setPwSubmit(){
    const pw=$("#imSpwPass").value||"";
    if(pw.length<8) return spwMsg("At least 8 characters.","err");
    $("#imSpwGo").disabled=true; spwMsg("Saving…");
    try{ const r=await (await fetch("/api/set-password",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({password:pw})})).json();
      if(r.ok){ $("#imSetPw").classList.remove("show"); await refresh(); toast("Password saved — you can sign in anywhere."); }
      else spwMsg(r.error||"That didn't work.","err");
    }catch(_){ spwMsg("Couldn't reach the server.","err"); }
    $("#imSpwGo").disabled=false;
  }

  /* ---------- post-checkout: /?welcome=1 (paid) or /?welcome=pending ---------- */
  function handleWelcome(){
    let w=null; try{ w=new URLSearchParams(location.search).get("welcome"); }catch(_){}
    if(!w) return;
    try{ const u=new URL(location.href); u.searchParams.delete("welcome"); history.replaceState({},"",u); }catch(_){}
    if(w==="1"){
      if(me.email && !me.has_password) openSetPassword(true);
      else toast(adFree?"You're ad-free ✓":"Thanks!");
    } else if(w==="pending"){
      toast("Payment received — unlocking your account…");
      setTimeout(()=>refresh().then(()=>{ if(me.email && !me.has_password) openSetPassword(true);
        else if(adFree) toast("You're ad-free ✓"); }), 2500);
    }
  }

  /* ---------- checkout ---------- */
  async function buyYear(){
    const consent=!!($("#imConsent")&&$("#imConsent").checked);
    try{ const r=await (await fetch("/api/checkout",{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json"},body:JSON.stringify({plan:"year",consent})})).json();
      if(r&&r.url) location.href=r.url; else toast(r&&r.error?r.error:"Checkout isn't available right now."); }
    catch(_){ toast("Checkout isn't available right now."); }
  }

  /* ---------- banner ---------- */
  function mountBanner(el){ if(!el) return; if(adFree){ el.style.display="none"; return; }
    el.classList.add("ad-banner");
    // House ad only — no third-party ad scripts (AdSense removed site-wide).
    el.innerHTML='<div class="house-ad">🎤 Your ad here — <a onclick="IM.buyYear()">remove ads for '+YEAR_PRICE+'</a></div>';
  }

  /* ---------- between-songs ad ---------- */
  function songFinished(){ if(adFree) return; plays++; try{ localStorage.setItem("im.plays",plays); }catch(_){}
    if(plays % SONGS_PER_AD === 0) showAd(); }
  function showAd(){ const m=$("#imAdMedia");
    if(AD_VIDEOS.length){ const src=AD_VIDEOS[Math.floor(Math.random()*AD_VIDEOS.length)];
      m.innerHTML='<video id="imAdVid" src="'+src+'" autoplay playsinline></video>';
      const v=$("#imAdVid"); if(v){ v.play().catch(()=>{ v.muted=true; v.play().catch(()=>{}); });
        v.addEventListener("ended",()=>{ const b=$("#imAdClose"); b.disabled=false; b.textContent="Close ✕"; }); }
    } else { m.innerHTML='<div class="house"><div class="big">🎤 iMicobo</div><div>Enjoying karaoke? Go ad-free for '+YEAR_PRICE+'.</div></div>'; }
    $("#imAd").classList.add("show");
    let n=AD_SECONDS; const btn=$("#imAdClose"); btn.disabled=true; btn.innerHTML='Close (<span id="imAdCount">'+n+'</span>)';
    clearInterval(adTimer); adTimer=setInterval(()=>{ n--; if(n<=0){ clearInterval(adTimer); btn.disabled=false; btn.textContent="Close ✕"; } else { const c=$("#imAdCount"); if(c) c.textContent=n; } },1000);
  }
  function closeAd(){ clearInterval(adTimer); const v=$("#imAdVid"); if(v){ try{ v.pause(); }catch(_){} } $("#imAdMedia").innerHTML=""; $("#imAd").classList.remove("show"); }
  function showAdNow(){ if(adFree) return; showAd(); }    // play the 5s ad immediately (e.g. after a Studio export)
  function promptAdFree(msg){
    let m=document.getElementById("imLimit");
    if(!m){ m=document.createElement("div"); m.className="im-modal"; m.id="imLimit";
      m.innerHTML='<div class="im-card"><h3>Go ad-free</h3><p class="sub" id="imLimitMsg"></p><button class="im-go" id="imLimitBuy">Go ad-free — '+YEAR_PRICE+'</button><button class="im-close" id="imLimitClose">Not now</button></div>';
      document.body.appendChild(m); document.getElementById("imLimitBuy").onclick=buyYear; document.getElementById("imLimitClose").onclick=function(){ m.classList.remove("show"); }; }
    document.getElementById("imLimitMsg").textContent=msg||""; m.classList.add("show");
  }

  /* ---------- boot ---------- */
  function boot(){ injectCSS(); injectDOM(); refresh().then(handleWelcome); }
  if(document.readyState==="loading") document.addEventListener("DOMContentLoaded",boot); else boot();

  return { refresh, isAdFree, mountBanner, songFinished, showAdNow, promptAdFree, buyYear, openAuth, openAccount, signout };
})();

/* ===================== lightweight first-party analytics =====================
   Anonymous: a random per-browser id + (best-effort) country. No IP is stored
   server-side. Powers the /admin.html dashboard. Pauses when the tab is hidden
   so it never adds background work to an idle tab. */
(function(){
  try{
    var vid = localStorage.getItem("im_vid");
    if(!vid){ vid = Date.now().toString(36) + Math.random().toString(36).slice(2,10); localStorage.setItem("im_vid", vid); }
    window.__imVid = vid;
    function geo(){ try{ return JSON.parse(localStorage.getItem("im_geo") || "{}"); }catch(_){ return {}; } }
    function send(type, extra){
      try{
        var g = geo();
        var b = Object.assign({ vid:vid, type:type, path:location.pathname,
          country:g.country||"", region:g.region||"", city:g.city||"",
          lat:g.lat, lng:g.lng, ref:document.referrer||"" }, extra || {});
        var s = JSON.stringify(b);
        if(navigator.sendBeacon) navigator.sendBeacon("/api/track", new Blob([s], {type:"application/json"}));
        else fetch("/api/track", { method:"POST", body:s, keepalive:true, headers:{"Content-Type":"application/json"} });
      }catch(_){}
    }
    window.imTrack = send;
    /* detect approximate location once, site-wide (cached forever per browser so it
       never re-hits the geo service), so even the home page shows up on the map */
    if(!geo().country){
      fetch("https://ipwho.is/?fields=country_code,city,region,latitude,longitude",{cache:"no-store"})
        .then(function(r){return r.json();})
        .then(function(d){ if(d && d.country_code){
          var g = { country:d.country_code, city:d.city||"", region:d.region||"",
                    lat:d.latitude, lng:d.longitude };
          try{ localStorage.setItem("im_geo", JSON.stringify(g)); localStorage.setItem("im_cc", d.country_code); }catch(_){}
          send("ping");   // re-ping so the first session carries its location
        } })
        .catch(function(){});
    }
    send("pageview");
    var hb = null;
    function start(){ if(!hb) hb = setInterval(function(){ if(!document.hidden) send("ping"); }, 25000); }
    function stop(){ if(hb){ clearInterval(hb); hb = null; } }
    document.addEventListener("visibilitychange", function(){ if(document.hidden) stop(); else { send("ping"); start(); } });
    start();
  }catch(_){}
})();
