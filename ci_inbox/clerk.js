"use strict";

// ClerkJS owns session refresh. Each private API request gets a short-lived token.
window.identityReady = (async () => {
  const form = document.getElementById("clerkForm");
  const signup = location.pathname === "/signup";
  const requested = new URLSearchParams(location.search).get("next") || "";
  const target = /^\/(overview|activity|inbox|repositories|pulls|pushes|runs|settings)(\?|$)/.test(requested) ? requested : "/overview";
  const next = "?next=" + encodeURIComponent(target);
  try {
    if (!window.Clerk || !window.__internal_ClerkUICtor) throw new Error("Unavailable");
    await Clerk.load({
      ui: {ClerkUI: window.__internal_ClerkUICtor},
      signInUrl: "/login" + next, signUpUrl: "/signup" + next,
      signInFallbackRedirectUrl: target, signUpFallbackRedirectUrl: target,
      afterSignOutUrl: "/",
      appearance: {options:{socialButtonsVariant:"blockButton"}, variables: {colorPrimary:"#6044e9", fontFamily:"Geist, system-ui, sans-serif", borderRadius:"0.65rem"}}
    });
    if (form) {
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
