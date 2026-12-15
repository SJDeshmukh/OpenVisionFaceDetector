package com.faceplugin.facerecognition;

import android.content.Context;
import android.content.SharedPreferences;
import android.util.Log;

import androidx.annotation.NonNull;
import androidx.security.crypto.EncryptedSharedPreferences;
import androidx.security.crypto.MasterKey;

import java.security.KeyStore;
import java.util.Map;
import java.util.Set;

/**
 * Single Keystore-backed preference store for application and session data.
 *
 * Existing installations are migrated transactionally from the historical
 * plaintext app_prefs file. The plaintext file is cleared only after the
 * encrypted commit succeeds, so an interrupted upgrade cannot lose a session.
 */
public final class SecurePreferences {
    private static final String TAG = "SecurePreferences";
    private static final String LEGACY_FILE = "app_prefs";
    private static final String SECURE_FILE = "secure_app_prefs_v1";
    private static final String MASTER_KEY_ALIAS = "tapinx_secure_preferences_key_v1";
    private static final String MIGRATION_MARKER = "__secure_migration_complete_v1";

    private static volatile SharedPreferences instance;

    private SecurePreferences() {}

    @NonNull
    public static SharedPreferences get(@NonNull Context context) {
        SharedPreferences current = instance;
        if (current != null) return current;

        synchronized (SecurePreferences.class) {
            if (instance == null) {
                Context appContext = context.getApplicationContext();
                try {
                    instance = create(appContext);
                } catch (Exception firstError) {
                    // A restored/corrupt encrypted file or invalidated hardware key is
                    // unusable. Remove only local secure state and require a new login;
                    // server attendance and resident data are never affected.
                    Log.e(TAG, "Secure storage was invalidated; creating a clean store", firstError);
                    recover(appContext);
                    try {
                        instance = create(appContext);
                    } catch (Exception secondError) {
                        throw new IllegalStateException("Secure credential storage is unavailable", secondError);
                    }
                }
                migrateLegacy(appContext, instance);
            }
            return instance;
        }
    }

    private static SharedPreferences create(Context context) throws Exception {
        MasterKey masterKey = new MasterKey.Builder(context, MASTER_KEY_ALIAS)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build();
        return EncryptedSharedPreferences.create(
                context,
                SECURE_FILE,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM
        );
    }

    private static void migrateLegacy(Context context, SharedPreferences secure) {
        if (secure.getBoolean(MIGRATION_MARKER, false)) return;

        SharedPreferences legacy = context.getSharedPreferences(LEGACY_FILE, Context.MODE_PRIVATE);
        SharedPreferences.Editor target = secure.edit();
        for (Map.Entry<String, ?> entry : legacy.getAll().entrySet()) {
            putValue(target, entry.getKey(), entry.getValue());
        }
        target.putBoolean(MIGRATION_MARKER, true);
        if (!target.commit()) {
            throw new IllegalStateException("Unable to commit encrypted preference migration");
        }
        // Clear secrets from the old XML only after every value is durable in the
        // encrypted store. commit() makes ordering explicit across a process crash.
        if (!legacy.edit().clear().commit()) {
            Log.w(TAG, "Encrypted migration succeeded but legacy cleanup must be retried");
        }
    }

    @SuppressWarnings("unchecked")
    private static void putValue(SharedPreferences.Editor editor, String key, Object value) {
        if (value instanceof String) editor.putString(key, (String) value);
        else if (value instanceof Integer) editor.putInt(key, (Integer) value);
        else if (value instanceof Long) editor.putLong(key, (Long) value);
        else if (value instanceof Float) editor.putFloat(key, (Float) value);
        else if (value instanceof Boolean) editor.putBoolean(key, (Boolean) value);
        else if (value instanceof Set) editor.putStringSet(key, (Set<String>) value);
    }

    private static void recover(Context context) {
        instance = null;
        context.deleteSharedPreferences(SECURE_FILE);
        try {
            KeyStore keyStore = KeyStore.getInstance("AndroidKeyStore");
            keyStore.load(null);
            if (keyStore.containsAlias(MASTER_KEY_ALIAS)) keyStore.deleteEntry(MASTER_KEY_ALIAS);
        } catch (Exception error) {
            Log.e(TAG, "Unable to remove invalidated Keystore entry", error);
        }
    }
}
