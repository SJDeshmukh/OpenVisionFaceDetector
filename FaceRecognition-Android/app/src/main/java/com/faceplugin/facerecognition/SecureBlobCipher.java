package com.faceplugin.facerecognition;

import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.nio.ByteBuffer;
import java.security.KeyStore;
import java.util.Arrays;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** Authenticated, device-bound encryption for biometric blobs stored in SQLite. */
public final class SecureBlobCipher {
    private static final byte[] MAGIC = new byte[]{'T', 'P', 'X', 1};
    private static final String KEY_ALIAS = "tapinx_biometric_blob_key_v1";
    private static final int GCM_TAG_BITS = 128;

    private SecureBlobCipher() {}

    public static byte[] encrypt(byte[] plain) {
        if (plain == null || plain.length == 0 || isEncrypted(plain)) return plain;
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey());
            byte[] iv = cipher.getIV();
            byte[] encrypted = cipher.doFinal(plain);
            return ByteBuffer.allocate(MAGIC.length + 1 + iv.length + encrypted.length)
                    .put(MAGIC)
                    .put((byte) iv.length)
                    .put(iv)
                    .put(encrypted)
                    .array();
        } catch (Exception error) {
            throw new IllegalStateException("Unable to encrypt biometric data", error);
        }
    }

    public static byte[] decrypt(byte[] stored) {
        if (stored == null || stored.length == 0 || !isEncrypted(stored)) return stored;
        try {
            ByteBuffer buffer = ByteBuffer.wrap(stored);
            byte[] magic = new byte[MAGIC.length];
            buffer.get(magic);
            int ivLength = Byte.toUnsignedInt(buffer.get());
            if (ivLength < 12 || ivLength > 32 || buffer.remaining() <= ivLength) {
                throw new IllegalArgumentException("Invalid encrypted biometric payload");
            }
            byte[] iv = new byte[ivLength];
            buffer.get(iv);
            byte[] encrypted = new byte[buffer.remaining()];
            buffer.get(encrypted);
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), new GCMParameterSpec(GCM_TAG_BITS, iv));
            return cipher.doFinal(encrypted);
        } catch (Exception error) {
            throw new IllegalStateException("Unable to decrypt biometric data", error);
        }
    }

    public static boolean isEncrypted(byte[] value) {
        return value != null && value.length > MAGIC.length + 1 &&
                Arrays.equals(MAGIC, Arrays.copyOf(value, MAGIC.length));
    }

    private static synchronized SecretKey getOrCreateKey() throws Exception {
        KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
        keyStore.load(null);
        java.security.Key existing = keyStore.getKey(KEY_ALIAS, null);
        if (existing instanceof SecretKey) return (SecretKey) existing;

        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true)
                .build());
        return generator.generateKey();
    }
}
