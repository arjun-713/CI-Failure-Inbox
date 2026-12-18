"use strict";

// ClerkJS owns session refresh. Each private API request gets a short-lived token.
window.identityReady = (async () => {
  const form = document.getElementById("clerkForm");
  const signup = location.pathname === "/signup";
  const requested = new URLSearchParams(location.search).get("next") || "";
  const local = document.body.hasAttribute("data-local");
  const target = local ? "/login?linked=1" :
    /^\/(overview|activity|inbox|repositories|pulls|pushes|runs|settings)(\?|$)/.test(requested) ? requested : "/overview";
  const next = local ? "" : "?next=" + encodeURIComponent(target);
  try {
    if (!window.Clerk || !window.__internal_ClerkUICtor) throw new Error("Unavailable");
    await Clerk.load({
      ui: {ClerkUI: window.__internal_ClerkUICtor},
      signInUrl: "/login" + next, signUpUrl: "/signup" + next,
      signInFallbackRedirectUrl: target, signUpFallbackRedirectUrl: target,
      afterSignOutUrl: "/",
      appearance: {options:{socialButtonsVariant:"blockButton"}, variables: {colorPrimary:"#a0410e", fontFamily:"Instrument Sans, system-ui, sans-serif", borderRadius:"0.65rem"}}
    });
    if (form && local) {
      const status = document.getElementById("loginStatus");
      const params = new URLSearchParams(location.search);
      const finish = "/login?complete=1";
      let intent;
      try {
        intent = sessionStorage.getItem("github-connect");
        sessionStorage.removeItem("github-connect");
      } catch {}
      if (params.has("callback")) {
        status.textContent = "Completing GitHub connection…";
        await Clerk.handleRedirectCallback({signInUrl:finish, signUpUrl:"/signup",
          continueSignUpUrl:"/signup", firstFactorUrl:finish, secondFactorUrl:finish,
          signInForceRedirectUrl:target, signUpForceRedirectUrl:target});
      } else if (Clerk.session?.status === "active" && (intent || params.has("linked"))) {
        status.textContent = "Verifying GitHub connection…";
        const token = await Clerk.session.getToken();
        const res = await fetch("/api/github/link", {method:"POST",body:"{}",
          headers:{"Content-Type":"application/json",Authorization:"Bearer "+token}});
        if (res.ok) location.replace("/repositories?connect=1");
        else {
          status.textContent = (await res.json()).error;
          if (res.status === 409) {
            const manage = document.createElement("button");
            manage.className = "btn";
            manage.textContent = "Open connected accounts";
            manage.onclick = ()=>Clerk.openUserProfile();
            form.append(manage);
          }
          const retry = document.createElement("button");
          retry.className = "btn";
          retry.textContent = "Retry connection";
          retry.onclick = ()=>location.replace(target);
          form.append(retry);
        }
      } else if (signup || params.has("complete")) {
        status.hidden = true;
        const opts = {routing:"hash",fallbackRedirectUrl:target,signInUrl:finish,signUpUrl:"/signup"};
        if (signup) Clerk.mountSignUp(form,opts);
        else Clerk.mountSignIn(form,opts);
      } else {
        const begin = async()=>{
          form.replaceChildren();
          status.textContent = "Opening GitHub…";
          if (Clerk.session?.status === "active") return location.replace(target);
          try {
            await Clerk.client.signIn.authenticateWithRedirect({
              strategy:"oauth_github",redirectUrl:"/login?callback=1",redirectUrlComplete:target
            });
          } catch {
            status.textContent = "Unable to start GitHub authorization. Try the Clerk connection screen.";
            const fallback = document.createElement("a");
            fallback.className = "btn";
            fallback.href = finish;
            fallback.textContent = "Continue with Clerk";
            form.append(fallback);
          }
        };
        if (intent === "start") await begin();
        else {
          status.textContent = "Use your GitHub account to list public repositories and filter your activity.";
          const connect = document.createElement("button");
          connect.className = "btn";
          connect.textContent = "Connect GitHub";
          connect.onclick = begin;
          form.append(connect);
        }
      }
    } else if (form) {
      // Leave sample mode before the OAuth redirect, even when Clerk already has a session.
      const cleared = await fetch("/api/logout", {method:"POST", headers:{"Content-Type":"application/json"},body:"{}"});
      if (!cleared.ok) throw new Error("Unable to leave sample mode");
      if (Clerk.session && Clerk.session.status === "active") {
        location.replace(target);
        return Clerk;
      }
      const opts = {routing:"hash", fallbackRedirectUrl:target, signInUrl:"/login" + next, signUpUrl:"/signup" + next};
      document.getElementById("loginStatus").hidden = true;
      if (signup) Clerk.mountSignUp(form, opts);
      else Clerk.mountSignIn(form, opts);
    } else {
      const profile = document.getElementById("accountButton");
      if (profile && Clerk.user) {
        profile.hidden = false;
        Clerk.mountUserButton(profile);
      }
      const original = Clerk.user?.id;
      Clerk.addListener(({user}) => {
        if (user?.id !== original) location.replace("/");
      });
    }
    return Clerk;
  } catch {
    const status = document.getElementById("loginStatus");
    if (status) {
      status.hidden = false;
      status.textContent = "Couldn’t load Clerk. Check your connection and reload.";
    }
    return null;
  }
})();
