package fr.bcnpisos.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Html;
import android.text.InputType;
import android.view.Menu;
import android.view.MenuItem;
import android.view.SubMenu;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The dashboard of each city, as the collector built it on GitHub (file appli.json.chiffre,
 * decrypted on the phone). The page is served from memory at https://appli.bcn-pisos.invalid/<city>/
 * (a name that exists nowhere: nothing leaves the phone), and its few calls to the old PC server
 * (favourites, notification filters, bus lines, the search button) are answered here (Pont).
 */
public class MainActivity extends Activity {
    static final String HOTE = "appli.bcn-pisos.invalid", BASE = "https://" + HOTE;
    static final String APPLI = "appli.json.chiffre", LIGNES = "lignes.json.chiffre";

    private static final int M_ACTU = 1, M_VILLES = 2, M_ALERTES = 3, M_VERIF = 4, M_TEST = 5, M_JETON = 6,
            M_CLE = 7, M_LANCER = 8, M_VILLE0 = 100;

    private WebView web;
    private Prefs prefs;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService bg = Executors.newCachedThreadPool();

    // the data, replaced as a whole when a new version arrives (read by the WebView's threads)
    private volatile Map<String, String> pages = Collections.emptyMap();   // city id -> page HTML
    private volatile Map<String, JSONObject> recherches = Collections.emptyMap();
    private volatile List<String[]> villes = Collections.emptyList();     // {id, name}
    private volatile String genere = "";
    private volatile long derniereActu = 0;
    private volatile boolean actuEnCours = false;
    private boolean pageMontree = false;
    private volatile String villeVoulue;          // asked by a notification, shown once the data is here
    private FrameLayout cadre;
    private AlertDialog dialogueCle;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        prefs = new Prefs(this);
        Alertes.canaux(this);
        cadre = new FrameLayout(this);
        setContentView(cadre);
        creerWeb();
        if (prefs.cle() == null) {
            // back from the file picker after Android closed the app: onActivityResult follows
            if (saved != null && saved.getBoolean("choixCle")) cleDemandee = saved.getBoolean("cleDemandee");
            else demanderCle(true);
        } else {
            demarrer(getIntent());
        }
    }

    private void creerWeb() {
        web = new WebView(this);
        cadre.addView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);           // the page keeps its filters in localStorage
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        web.addJavascriptInterface(new Pont(), "BcnAppli");
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new Client());
        web.setDownloadListener((url, ua, cd, mime, len) -> toast("L'export CSV n'est pas disponible dans l'appli."));
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        out.putBoolean("choixCle", choixCle);
        out.putBoolean("cleDemandee", cleDemandee);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String v = intent.getStringExtra("ville");
        if (v == null) return;
        if (pages.containsKey(v)) afficher(v);
        else villeVoulue = v;
    }

    @Override
    protected void onResume() {
        super.onResume();
        web.onResume();
        // back on screen: the page asks for news (api/etat) and reloads itself if there are some
        if (pageMontree) web.evaluateJavascript("window.bcnVerifier && window.bcnVerifier()", null);
    }

    @Override
    protected void onPause() {
        web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        web.removeJavascriptInterface("BcnAppli");
        web.destroy();
        bg.shutdown();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        // only back to an earlier city page, never to the "Chargement…" screen
        android.webkit.WebBackForwardList h = web.copyBackForwardList();
        int i = h.getCurrentIndex();
        if (i > 0 && h.getItemAtIndex(i - 1).getUrl().startsWith(BASE + "/")) web.goBack();
        else super.onBackPressed();
    }

    // ------------------------------------------------------------------ start
    private void demarrer(Intent intent) {
        String voulue = intent == null ? null : intent.getStringExtra("ville");
        if (voulue != null) villeVoulue = voulue;
        message("Chargement…", "Déchiffrement des annonces.");
        bg.execute(() -> {
            byte[] k = prefs.cle();
            try {
                String txt = Donnees.lire(this, k, APPLI);
                if (txt != null) {
                    charger(txt);
                    ui.post(() -> afficher(voulue));
                } else {
                    ui.post(() -> message("Premier chargement…", "Téléchargement des annonces depuis GitHub."));
                }
            } catch (Exception e) {
                // unreadable copy (new key, new format…): forgotten, the download below replaces it
                Donnees.oublier(this, prefs, APPLI);
            }
            actualiser(false, null);
        });
        notifications();
        Veille.planifier(this);
        bg.execute(() -> {
            try {
                Alertes.verifier(this, false);
            } catch (Exception ignored) {
            }
        });
    }

    /** Downloads appli.json.chiffre if it changed (at most once a minute unless `force`). */
    private void actualiser(boolean force, String voulue) {
        if (actuEnCours || (!force && System.currentTimeMillis() - derniereActu < 60_000)) return;
        actuEnCours = true;
        derniereActu = System.currentTimeMillis();
        String msg;
        try {
            String txt = Donnees.actualiser(this, prefs, prefs.cle(), APPLI);
            if (txt != null) {
                charger(txt);
                ui.post(() -> {
                    if (!pageMontree) afficher(voulue);
                    else web.evaluateJavascript("window.bcnVerifier && window.bcnVerifier()", null);
                });
                try {
                    Alertes.verifier(this, false);   // new data: maybe new listings to notify
                } catch (Exception ignored) {
                }
                msg = "Annonces mises à jour.";
            } else {
                msg = "Déjà à jour.";
            }
        } catch (Exception e) {
            if (e instanceof org.json.JSONException) Donnees.oublier(this, prefs, APPLI);   // unexpected format
            msg = "Mise à jour impossible : " + e.getMessage();
            final String m = msg;
            ui.post(() -> {
                if (!pageMontree) message("Pas de données", m + "\n\nMenu ⋮ › Actualiser pour réessayer.");
            });
        } finally {
            actuEnCours = false;
        }
        if (force) {
            final String m = msg;
            ui.post(() -> toast(m));
        }
    }

    private static final String PONT_JS = "<script>(function(){var n=0,p=Date.now().toString(36)+Math.random().toString(36).slice(2,8),w={},"
            + "f0=window.fetch.bind(window);"
            + "window.__bcnRep=function(i,c,b){var r=w[i];delete w[i];if(r)r(new Response(b,{status:c,"
            + "headers:{'Content-Type':'application/json'}}));};"
            + "window.fetch=function(u,o){try{var url=new URL(typeof u==='string'?u:u.url,location.href);"
            + "if(url.host===location.host&&url.pathname.indexOf('/api/')>=0){o=o||{};var i=p+'_'+(++n);"
            + "return new Promise(function(res){w[i]=res;BcnAppli.api(i,(o.method||'GET').toUpperCase(),"
            + "url.pathname+url.search,typeof o.body==='string'?o.body:'');});}}catch(e){}"
            + "return f0(u,o);};})();</script>";

    /** Reads a decrypted appli.json; the first time, takes the favourites and filters the PC had. */
    private void charger(String txt) throws Exception {
        JSONObject o = new JSONObject(txt);
        JSONArray rs = o.getJSONArray("recherches");
        Map<String, String> p = new HashMap<>();
        Map<String, JSONObject> r = new HashMap<>();
        List<String[]> v = new ArrayList<>();
        for (int i = 0; i < rs.length(); i++) {
            JSONObject x = rs.getJSONObject(i);
            String id = x.getString("id"), html = x.getString("page");
            int h = html.indexOf("<head>");
            p.put(id, h < 0 ? PONT_JS + html : html.substring(0, h + 6) + PONT_JS + html.substring(h + 6));
            x.remove("page");
            r.put(id, x);
            v.add(new String[]{id, x.optString("nom", id)});
            if (prefs.perso(id) == null && x.optJSONObject("perso") != null) prefs.setPerso(id, x.getJSONObject("perso"));
            if (!prefs.filtresFaits(id) && x.optJSONObject("filtres_notif") != null)
                prefs.setFiltres(id, x.getJSONObject("filtres_notif"));
        }
        pages = p;
        recherches = r;
        villes = v;
        genere = o.optString("genere", "");
        ui.post(this::invalidateOptionsMenu);
    }

    private void afficher(String ville) {
        if (ville == null) ville = villeVoulue;
        villeVoulue = null;
        if (pages.isEmpty()) {
            message("Pas de données", "Les données reçues ne contiennent aucune recherche.");
            return;
        }
        String id = ville != null && pages.containsKey(ville) ? ville
                : pages.containsKey(prefs.ville()) ? prefs.ville() : villes.get(0)[0];
        prefs.setVille(id);
        pageMontree = true;
        web.loadUrl(BASE + "/" + id + "/?appli=1");
        titre();
    }

    private String nomVille(String id) {
        for (String[] v : villes) if (v[0].equals(id)) return v[1];
        return null;
    }

    private void titre() {
        String n = nomVille(prefs.ville());
        setTitle(n == null ? "bcn-pisos" : "bcn-pisos · " + n);
    }

    private void message(String titre, String texte) {
        pageMontree = false;
        String html = "<html><head><meta name='viewport' content='width=device-width,initial-scale=1'></head>"
                + "<body style='font:16px/1.5 sans-serif;padding:24px;color:#1d1d1b'><h2>"
                + Html.escapeHtml(titre) + "</h2><p style='white-space:pre-line'>" + Html.escapeHtml(texte)
                + "</p></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    // ------------------------------------------------------------------ the page
    private class Client extends WebViewClient {
        @Override
        public void doUpdateVisitedHistory(WebView v, String url, boolean reload) {
            Uri u = Uri.parse(url);
            List<String> seg = u.getPathSegments();
            if (HOTE.equals(u.getHost()) && !seg.isEmpty() && pages.containsKey(seg.get(0))) {
                prefs.setVille(seg.get(0));
                titre();
            }
        }

        @Override
        public boolean onRenderProcessGone(WebView v, android.webkit.RenderProcessGoneDetail d) {
            // the page's process died (memory): a new WebView, instead of Android closing the app
            if (v != web) return true;
            cadre.removeView(web);
            web.destroy();
            creerWeb();
            pageMontree = false;
            afficher(prefs.ville());
            return true;
        }

        @Override
        public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
            Uri u = r.getUrl();
            if (!HOTE.equals(u.getHost())) return null;          // Leaflet, map tiles, photos: the network
            List<String> seg = u.getPathSegments();
            String html = seg.size() == 1 ? pages.get(seg.get(0)) : null;
            if (html == null && seg.isEmpty() && !villes.isEmpty())
                html = "<script>location.replace('/" + villes.get(0)[0] + "/?appli=1')</script>";
            if (html == null) return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found",
                    new HashMap<>(), new ByteArrayInputStream(new byte[0]));
            Map<String, String> h = new HashMap<>();
            h.put("Cache-Control", "no-store");
            return new WebResourceResponse("text/html", "utf-8", 200, "OK", h,
                    new ByteArrayInputStream(html.getBytes(StandardCharsets.UTF_8)));
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            Uri u = r.getUrl();
            if (HOTE.equals(u.getHost())) {
                List<String> seg = u.getPathSegments();
                if (u.getQueryParameter("appli") == null) {        // the page's city links: keep the phone layout
                    v.loadUrl(u.buildUpon().appendQueryParameter("appli", "1").build().toString());
                    return true;
                }
                return false;
            }
            if (!r.isForMainFrame()) return false;
            ouvrir(u.toString());       // listing pages, maps…: in the browser or the site's app
            return true;
        }
    }

    private void ouvrir(String url) {
        if (!url.startsWith("https://") && !url.startsWith("http://")) return;
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
        } catch (ActivityNotFoundException e) {
            toast("Aucune application pour ouvrir ce lien.");
        }
    }

    /** Answers the page's calls to api/… (formerly the PC server's). */
    private class Pont {
        @JavascriptInterface
        public void api(String id, String methode, String chemin, String corps) {
            try {
                bg.execute(() -> repondreA(id, methode, chemin, corps));
            } catch (java.util.concurrent.RejectedExecutionException ignored) {
                // the activity is closing
            }
        }
    }

    private void repondreA(String id, String methode, String chemin, String corps) {
        int code = 200;
        String rep;
        try {
            rep = repondre(methode, chemin, corps);
            if (rep == null) {
                code = 404;
                rep = "{\"erreur\":\"introuvable\"}";
            }
        } catch (Exception e) {
            code = 500;
            rep = new JSONObject(Collections.singletonMap("erreur", String.valueOf(e.getMessage()))).toString();
        }
        final int c = code;
        final String b = rep;
        ui.post(() -> {
            if (!isDestroyed()) web.evaluateJavascript("window.__bcnRep&&window.__bcnRep("
                    + JSONObject.quote(id) + "," + c + "," + JSONObject.quote(b) + ")", null);
        });
    }

    private String repondre(String methode, String chemin, String corps) throws Exception {
        Uri u = Uri.parse(BASE + chemin);
        List<String> seg = u.getPathSegments();
        boolean post = "POST".equals(methode);
        if (seg.size() == 2 && "api".equals(seg.get(0))) {
            if ("notifications".equals(seg.get(1)) && !post) {
                JSONArray a = new JSONArray();
                for (String[] v : villes) a.put(etatNotif(v[0]));
                return new JSONObject().put("villes", a).toString();
            }
            return null;    // api/ecran (the PC's screen), api/recherches…: no more PC
        }
        if (seg.size() != 3 || !"api".equals(seg.get(1)) || !pages.containsKey(seg.get(0))) return null;
        String ville = seg.get(0), quoi = seg.get(2);
        switch (quoi) {
            case "etat":
                bg.execute(() -> actualiser(false, null));
                return etat(ville).toString();
            case "recherche":
                if (!post) return null;
                lancer();
                return etat(ville).toString();
            case "notifications":
                if (post) {
                    JSONObject b = new JSONObject(corps);
                    JSONObject f = b.optJSONObject("filtres");
                    if (f != null) f.put("enregistre", Alertes.iso(LocalDateTime.now()));
                    prefs.setFiltres(ville, f);
                }
                return etatNotif(ville).toString();
            case "perso":
                if (post) {
                    JSONObject b = new JSONObject(corps), p = new JSONObject();
                    for (String k : new String[]{"favs", "hidden"}) {
                        Set<String> s = new LinkedHashSet<>(Alertes.liste(b.optJSONArray(k)));
                        List<String> l = new ArrayList<>(s);
                        Collections.sort(l);
                        p.put(k, new JSONArray(l.subList(0, Math.min(5000, l.size()))));
                    }
                    p.put("maj", Alertes.iso(LocalDateTime.now()));
                    prefs.setPerso(ville, p);
                    return p.toString();
                }
                JSONObject p = prefs.perso(ville);
                return p == null ? "{}" : p.toString();
            case "ligne":
                return ligne(ville, u.getQueryParameter("id"));
            default:
                return null;
        }
    }

    /** What the page's search button shows (formerly the server's search state). */
    private JSONObject etat(String ville) throws Exception {
        JSONObject e = new JSONObject();
        long t = prefs.lancement();
        String depuis = t == 0 ? "" : Alertes.iso(LocalDateTime.ofInstant(Instant.ofEpochMilli(t), ZoneId.systemDefault()));
        boolean enCours = t != 0 && genere.compareTo(depuis) < 0 && System.currentTimeMillis() - t < 40 * 60_000L;
        e.put("en_cours", enCours);
        if (enCours) e.put("phase", "recherche");
        e.put("en_attente", false);
        if (!prefs.erreurLancement().isEmpty()) e.put("erreur", prefs.erreurLancement());
        LocalDateTime n = LocalDateTime.now().withSecond(0).withNano(0);
        int m = n.getMinute();
        LocalDateTime proch = m < 7 ? n.withMinute(7) : m < 37 ? n.withMinute(37) : n.plusHours(1).withMinute(7);
        e.put("prochaine_auto", Alertes.iso(proch));
        JSONObject r = recherches.get(ville);
        if (r != null && !r.optString("fin", "").isEmpty()) e.put("derniere", new JSONObject().put("fin", r.optString("fin")));
        e.put("maj", genere);
        return e;
    }

    private JSONObject etatNotif(String ville) throws Exception {
        JSONObject r = recherches.get(ville), reg = r == null ? null : r.optJSONObject("reglages");
        JSONObject f = prefs.filtres(ville);
        boolean actif = prefs.alertes() && (reg == null || reg.optBoolean("actif", true))
                && (f == null || f.optBoolean("actif", true));
        return new JSONObject().put("id", ville).put("nom", nomVille(ville)).put("filtres", f == null ? JSONObject.NULL : f)
                .put("actif", actif)
                .put("resume", !prefs.alertes() ? "alertes désactivées dans le menu de l'appli"
                        : f != null && !f.optBoolean("actif", true) ? "aucune notification" : Alertes.resume(f, reg));
    }

    private volatile JSONObject lignes;

    /** A bus line's route (file lignes.json.chiffre, downloaded the first time a bus line is picked). */
    private String ligne(String ville, String lid) throws Exception {
        if (lid == null) return null;
        if (lignes == null) {
            byte[] k = prefs.cle();
            String txt = null;
            try {
                txt = Donnees.actualiser(this, prefs, k, LIGNES);
            } catch (java.io.IOException e) {
                // offline: the copy below, if any
            }
            if (txt == null) txt = Donnees.lire(this, k, LIGNES);
            if (txt == null) return null;
            lignes = new JSONObject(txt);
        }
        JSONObject v = lignes.optJSONObject(ville);
        Object tr = v == null ? null : v.opt(lid);
        return tr == null ? null : new JSONObject().put("id", lid).put("traces", tr).toString();
    }

    private void lancer() {
        String jeton = prefs.jeton();
        if (jeton.isEmpty()) {
            prefs.setErreurLancement("pour lancer une recherche depuis le téléphone, ajoutez un jeton GitHub "
                    + "(menu ⋮ › Jeton GitHub). Sinon, elles ont lieu toutes les 30 min.");
            return;
        }
        try {
            Api.lancerCollecte(prefs.depot(), jeton);
            prefs.setErreurLancement("");
            prefs.setLancement(System.currentTimeMillis());
            ui.post(() -> toast("Recherche lancée sur GitHub : environ 10 minutes."));
        } catch (Exception e) {
            prefs.setErreurLancement(e.getMessage());
        }
    }

    // ------------------------------------------------------------------ menu
    @Override
    public boolean onCreateOptionsMenu(Menu m) {
        m.add(0, M_ACTU, 0, "Actualiser").setShowAsAction(MenuItem.SHOW_AS_ACTION_IF_ROOM);
        if (villes.size() > 1) {
            SubMenu sm = m.addSubMenu(0, M_VILLES, 1, "Changer de ville");
            for (int i = 0; i < villes.size(); i++) sm.add(0, M_VILLE0 + i, i, villes.get(i)[1]);
        }
        m.add(0, M_LANCER, 2, "Lancer une recherche");
        m.add(0, M_ALERTES, 3, "Alertes (nouvelles annonces)").setCheckable(true).setChecked(prefs.alertes());
        m.add(0, M_VERIF, 4, "Vérifier les alertes maintenant");
        m.add(0, M_TEST, 5, "Tester une notification");
        m.add(0, M_JETON, 6, "Jeton GitHub…");
        m.add(0, M_CLE, 7, "Clé de déchiffrement…");
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        int id = item.getItemId();
        List<String[]> v = villes;
        if (id >= M_VILLE0 && id < M_VILLE0 + v.size()) {
            afficher(v.get(id - M_VILLE0)[0]);
            return true;
        }
        switch (id) {
            case M_ACTU:
                toast("Recherche de nouvelles données…");
                bg.execute(() -> actualiser(true, null));
                return true;
            case M_LANCER:
                bg.execute(() -> {
                    lancer();
                    String err = prefs.erreurLancement();
                    if (!err.isEmpty()) ui.post(() -> toast("Impossible : " + err));
                });
                return true;
            case M_ALERTES:
                prefs.setAlertes(!prefs.alertes());
                item.setChecked(prefs.alertes());
                Veille.planifier(this);
                toast(prefs.alertes() ? "Alertes activées (vérification toutes les 30 min)." : "Alertes désactivées.");
                return true;
            case M_VERIF:
                bg.execute(() -> {
                    String msg;
                    try {
                        msg = Alertes.verifier(this, true).toString();
                    } catch (Exception e) {
                        msg = "Vérification impossible : " + e.getMessage();
                    }
                    final String m = msg;
                    ui.post(() -> toast(m));
                });
                return true;
            case M_TEST:
                if (Build.VERSION.SDK_INT >= 33
                        && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    toast("Les notifications sont bloquées : autorisez-les dans les réglages d'Android.");
                    notifications();
                    return true;
                }
                bg.execute(() -> Alertes.notifier(this, Alertes.CH_ANNONCES, 3, "bcn-pisos",
                        "Les notifications fonctionnent.", "", null, null, null));
                return true;
            case M_JETON:
                demanderJeton();
                return true;
            case M_CLE:
                demanderCle(false);
                return true;
            default:
                return super.onOptionsItemSelected(item);
        }
    }

    private void notifications() {
        if (Build.VERSION.SDK_INT >= 33 && !prefs.notifDemandee()
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            prefs.setNotifDemandee();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (results.length > 0 && results[0] != PackageManager.PERMISSION_GRANTED)
            toast("Sans cette autorisation, les alertes ne s'afficheront pas.");
    }

    private EditText champ(String valeur, boolean secret) {
        EditText e = new EditText(this);
        e.setSingleLine(true);
        e.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS : 0));
        if (valeur != null) e.setText(valeur);
        return e;
    }

    private FrameLayout boite(android.view.View v) {
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        FrameLayout box = new FrameLayout(this);
        box.setPadding(pad, pad / 2, pad, 0);
        box.addView(v);
        return box;
    }

    private void demanderCle(boolean premiere) {
        EditText e = champ("", true);
        e.setHint("44 caractères, finit par =");
        if (dialogueCle != null && dialogueCle.isShowing()) dialogueCle.dismiss();
        dialogueCle = new AlertDialog.Builder(this)
                .setTitle("Clé de déchiffrement")
                .setMessage("Les annonces sont chiffrées sur GitHub. Collez ici la clé : le contenu du fichier "
                        + ".cle de l'ordinateur. Elle reste sur ce téléphone, protégée par le coffre d'Android.")
                .setView(boite(e))
                .setCancelable(!premiere)
                .setPositiveButton("OK", (d, w) -> {
                    String s = e.getText().toString().replaceAll("\\s", "");
                    try {
                        Coffre.cle(s);
                    } catch (Exception x) {
                        toast("Clé invalide : 44 caractères attendus.");
                        demanderCle(premiere);
                        return;
                    }
                    try {
                        prefs.setCle(s);
                    } catch (Exception x) {
                        toast("Enregistrement impossible : " + x.getMessage());
                        return;
                    }
                    cleEnregistree();
                })
                .setNeutralButton("Choisir le fichier .cle…", (d, w) -> {
                    cleDemandee = premiere;
                    choixCle = true;
                    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                            .setType("*/*");
                    try {
                        startActivityForResult(i, R_CLE);
                    } catch (ActivityNotFoundException x) {
                        toast("Aucun sélecteur de fichiers sur ce téléphone : collez la clé.");
                        demanderCle(premiere);
                    }
                })
                .setNegativeButton(premiere ? null : "Annuler", null)
                .show();
    }

    private static final int R_CLE = 2;
    private boolean cleDemandee, choixCle;

    @Override
    protected void onActivityResult(int code, int res, Intent data) {
        super.onActivityResult(code, res, data);
        if (code != R_CLE) return;
        choixCle = false;
        if (res != RESULT_OK || data == null || data.getData() == null) {
            if (cleDemandee || prefs.cle() == null) demanderCle(true);
            return;
        }
        String s;
        try (java.io.InputStream in = getContentResolver().openInputStream(data.getData())) {
            s = new String(Api.read(in, 4096), StandardCharsets.UTF_8).replaceAll("\\s", "");
            Coffre.cle(s);
            prefs.setCle(s);
        } catch (Exception x) {
            toast("Ce fichier n'est pas une clé valide.");
            demanderCle(cleDemandee || prefs.cle() == null);
            return;
        }
        toast("Clé enregistrée. Vous pouvez supprimer le fichier .cle du téléphone.");
        cleEnregistree();
    }

    private void cleEnregistree() {
        if (dialogueCle != null && dialogueCle.isShowing()) dialogueCle.dismiss();
        Donnees.effacer(this, prefs);
        pages = Collections.emptyMap();
        lignes = null;
        derniereActu = 0;
        demarrer(getIntent());
    }

    private void demanderJeton() {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        EditText depot = champ(prefs.depot(), false);
        EditText jeton = champ("", true);
        jeton.setHint(prefs.jeton().isEmpty() ? "aucun jeton" : "jeton enregistré (laisser vide pour le garder)");
        l.addView(depot);
        l.addView(jeton);
        new AlertDialog.Builder(this)
                .setTitle("GitHub")
                .setMessage("Dépôt, puis jeton (facultatif) : un jeton « fine-grained » limité à ce seul dépôt, "
                        + "avec seulement Actions : lecture et écriture (pour lancer une recherche), et Contents : "
                        + "lecture si le dépôt est privé. Jamais de droit d'écriture sur le code.")
                .setView(boite(l))
                .setPositiveButton("Enregistrer", (d, w) -> {
                    String dep = depot.getText().toString().trim();
                    boolean change = !dep.isEmpty() && !dep.equals(prefs.depot());
                    if (change) {
                        prefs.setDepot(dep);
                        Donnees.effacer(this, prefs);
                    }
                    try {
                        String t = jeton.getText().toString().trim();
                        if (!t.isEmpty()) prefs.setJeton(t);
                    } catch (Exception x) {
                        toast("Enregistrement impossible : " + x.getMessage());
                    }
                    bg.execute(() -> actualiser(true, null));
                })
                .setNeutralButton("Effacer le jeton", (d, w) -> {
                    try {
                        prefs.setJeton("");
                        toast("Jeton effacé.");
                    } catch (Exception ignored) {
                    }
                })
                .setNegativeButton("Annuler", null)
                .show();
    }

    private void toast(String s) {
        Toast.makeText(this, s, Toast.LENGTH_LONG).show();
    }
}
