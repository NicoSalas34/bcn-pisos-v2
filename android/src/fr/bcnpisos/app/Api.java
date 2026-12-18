package fr.bcnpisos.app;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * GitHub, the only server: the encrypted files of the `donnees` branch, and (with a token) the
 * button that starts a search. No library: the app has no dependencies.
 */
final class Api {
    private Api() {}

    static final class Fichier {
        final int code;          // 200, or 304 = unchanged since the ETag given
        final byte[] corps;
        final String etag;

        Fichier(int code, byte[] corps, String etag) {
            this.code = code;
            this.corps = corps;
            this.etag = etag;
        }
    }

    /**
     * A file of the `donnees` branch. Without a token: raw.githubusercontent.com (public repository,
     * no rate limit to speak of). With one: the API (private repository too).
     */
    static Fichier fichier(String depot, String jeton, String nom, String etag) throws IOException {
        boolean api = jeton != null && !jeton.isEmpty();
        String sha = null;
        if (api) {
            // the API gives no ETag for raw content: the branch's commit (40 bytes) tells if anything changed
            sha = brancheSha(depot, jeton);
            if (etag != null && etag.equals("sha:" + sha)) return new Fichier(304, null, etag);
        }
        String url = api ? "https://api.github.com/repos/" + depot + "/contents/" + nom + "?ref=donnees"
                : "https://raw.githubusercontent.com/" + depot + "/donnees/" + nom;
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(15000);
            c.setReadTimeout(60000);
            c.setRequestProperty("User-Agent", "bcn-pisos-android");
            if (etag != null && !etag.isEmpty()) c.setRequestProperty("If-None-Match", etag);
            if (api) {
                c.setRequestProperty("Authorization", "Bearer " + jeton);
                c.setRequestProperty("Accept", "application/vnd.github.raw");
                c.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
            }
            int code = c.getResponseCode();
            if (code == 304) return new Fichier(304, null, etag);
            if (code != 200) throw new IOException(message(code, api));
            return new Fichier(200, read(c.getInputStream(), 32 << 20), api ? "sha:" + sha : c.getHeaderField("ETag"));
        } finally {
            c.disconnect();
        }
    }

    private static String brancheSha(String depot, String jeton) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(
                "https://api.github.com/repos/" + depot + "/commits/donnees").openConnection();
        try {
            c.setConnectTimeout(15000);
            c.setReadTimeout(20000);
            c.setRequestProperty("User-Agent", "bcn-pisos-android");
            c.setRequestProperty("Authorization", "Bearer " + jeton);
            c.setRequestProperty("Accept", "application/vnd.github.sha");
            c.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
            int code = c.getResponseCode();
            if (code != 200) throw new IOException(message(code, true));
            return new String(read(c.getInputStream(), 1024), StandardCharsets.US_ASCII).trim();
        } finally {
            c.disconnect();
        }
    }

    private static String message(int code, boolean api) {
        if (code == 404) return api ? "fichier introuvable (dépôt ou jeton ?)"
                : "fichier introuvable : le dépôt est-il public ? Sinon, ajoutez un jeton GitHub";
        if (code == 401 || code == 403) return "accès refusé par GitHub (jeton expiré ou sans droit ?)";
        return "GitHub a répondu " + code;
    }

    /** Starts the "Collecte" workflow (needs a token allowed to: Actions, read and write). */
    static void lancerCollecte(String depot, String jeton) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(
                "https://api.github.com/repos/" + depot + "/actions/workflows/collecte.yml/dispatches").openConnection();
        try {
            c.setConnectTimeout(15000);
            c.setReadTimeout(20000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("User-Agent", "bcn-pisos-android");
            c.setRequestProperty("Authorization", "Bearer " + jeton);
            c.setRequestProperty("Accept", "application/vnd.github+json");
            c.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
            c.setRequestProperty("Content-Type", "application/json");
            byte[] b = "{\"ref\":\"main\"}".getBytes(StandardCharsets.UTF_8);
            c.setFixedLengthStreamingMode(b.length);
            try (OutputStream o = c.getOutputStream()) {
                o.write(b);
            }
            int code = c.getResponseCode();
            if (code != 204) throw new IOException(code == 403 || code == 404
                    ? "le jeton GitHub n'a pas le droit « Actions : lecture et écriture » sur le dépôt"
                    : "GitHub a répondu " + code);
        } finally {
            c.disconnect();
        }
    }

    static byte[] read(InputStream in, int max) throws IOException {
        try (InputStream s = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[16384];
            int n;
            while ((n = s.read(buf)) > 0) {
                out.write(buf, 0, n);
                if (out.size() > max) throw new IOException("réponse trop grande");
            }
            return out.toByteArray();
        }
    }

    /** The listing's photo, shrunk for a notification; null if it cannot be had quickly. */
    static Bitmap image(String url) {
        if (url == null || !url.startsWith("https://")) return null;
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(5000);
            c.setReadTimeout(8000);
            byte[] data;
            try {
                if (c.getResponseCode() != 200) return null;
                data = read(c.getInputStream(), 4 << 20);
            } finally {
                c.disconnect();
            }
            BitmapFactory.Options o = new BitmapFactory.Options();
            o.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, o);
            int sample = 1;
            while (o.outWidth / (sample * 2) >= 400 && o.outHeight / (sample * 2) >= 300) sample *= 2;
            BitmapFactory.Options d = new BitmapFactory.Options();
            d.inSampleSize = sample;
            return BitmapFactory.decodeByteArray(data, 0, data.length, d);
        } catch (Exception e) {
            return null;
        }
    }
}
