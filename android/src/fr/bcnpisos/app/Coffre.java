package fr.bcnpisos.app;

import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.util.Arrays;
import java.util.Base64;
import java.util.zip.GZIPInputStream;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * The files of the `donnees` branch: AES-256-GCM, b"BCNP1" + 12-byte nonce + ciphertext-and-tag,
 * the header as associated data (same format as bcn_pisos/coffre.py).
 * Also keeps the app's own secrets encrypted by a key that never leaves the Android Keystore.
 */
final class Coffre {
    private Coffre() {}

    private static final byte[] ENTETE = "BCNP1".getBytes(StandardCharsets.US_ASCII);
    private static final String ALIAS = "bcn-pisos";

    static byte[] cle(String base64) {
        byte[] k = Base64.getDecoder().decode(base64.trim());
        if (k.length != 32) throw new IllegalArgumentException("32 octets attendus");
        return k;
    }

    static byte[] dechiffrer(byte[] blob, byte[] k) throws GeneralSecurityException {
        if (blob.length < ENTETE.length + 12 + 16 || !Arrays.equals(Arrays.copyOf(blob, ENTETE.length), ENTETE))
            throw new GeneralSecurityException("format inconnu");
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE, new SecretKeySpec(k, "AES"),
                new GCMParameterSpec(128, blob, ENTETE.length, 12));
        c.updateAAD(ENTETE);
        int debut = ENTETE.length + 12;
        return c.doFinal(blob, debut, blob.length - debut);
    }

    static byte[] gunzip(byte[] gz) throws IOException {
        return Api.read(new GZIPInputStream(new ByteArrayInputStream(gz)), 64 << 20);
    }

    /** Decrypts then decompresses a .json.chiffre file of the branch. */
    static String ouvrir(byte[] blob, byte[] k) throws GeneralSecurityException, IOException {
        return new String(gunzip(dechiffrer(blob, k)), StandardCharsets.UTF_8);
    }

    // ------------------------------------------------------------ Android Keystore
    private static SecretKey cleAppareil() throws GeneralSecurityException, IOException {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        KeyStore.Entry e = ks.getEntry(ALIAS, null);
        if (e instanceof KeyStore.SecretKeyEntry) return ((KeyStore.SecretKeyEntry) e).getSecretKey();
        KeyGenerator g = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        g.init(new KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build());
        return g.generateKey();
    }

    static String proteger(String clair) throws GeneralSecurityException, IOException {
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.ENCRYPT_MODE, cleAppareil());
        byte[] iv = c.getIV(), ct = c.doFinal(clair.getBytes(StandardCharsets.UTF_8));
        byte[] out = Arrays.copyOf(iv, iv.length + ct.length);
        System.arraycopy(ct, 0, out, iv.length, ct.length);
        return iv.length + ":" + Base64.getEncoder().encodeToString(out);
    }

    static String devoiler(String protege) throws GeneralSecurityException, IOException {
        int i = protege.indexOf(':');
        int n = Integer.parseInt(protege.substring(0, i));
        byte[] b = Base64.getDecoder().decode(protege.substring(i + 1));
        Cipher c = Cipher.getInstance("AES/GCM/NoPadding");
        c.init(Cipher.DECRYPT_MODE, cleAppareil(), new GCMParameterSpec(128, b, 0, n));
        return new String(c.doFinal(b, n, b.length - n), StandardCharsets.UTF_8);
    }
}
