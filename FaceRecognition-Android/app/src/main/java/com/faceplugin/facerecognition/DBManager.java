package com.faceplugin.facerecognition;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import java.io.ByteArrayOutputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Calendar;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;
import java.util.UUID;
import java.util.concurrent.CopyOnWriteArrayList;
 
 public class DBManager extends SQLiteOpenHelper {
 
     public static CopyOnWriteArrayList<Person> personList = new CopyOnWriteArrayList<Person>();

    public DBManager(Context context) {
        super(context, "mydb" , null, 24);
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        // TODO Auto-generated method stub
        db.execSQL(
                "create table person " +
                        "(local_uid text, id text, name text, face blob, templates blob, phone text, department text, designation text, shift text, custom_data text, synced integer default 1, display_id integer default 0, image_url text)"
        );
        db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_person_local_uid ON person(local_uid)");
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_person_id ON person(id)");
        db.execSQL("CREATE INDEX IF NOT EXISTS idx_person_display_id ON person(display_id)");
        db.execSQL(
                "create table attendance_queue " +
                        "(id integer primary key autoincrement, person_id text, local_uid text, name text, timestamp text, status text, image blob, is_late integer, explicit_status integer default 0, previous_status text, previous_timestamp text, sync_state text default 'pending', attempts integer default 0, last_error text, source_timezone text)"
        );
        db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_queue_event ON attendance_queue(ifnull(person_id, ''), ifnull(local_uid, ''), timestamp)");
        db.execSQL(
                "create table attendance_state " +
                        "(id_key text primary key, person_id text, local_uid text, name text, last_status text, last_timestamp text, operational_date text)"
        );
        db.execSQL(
                "create table delete_queue " +
                        "(id integer primary key autoincrement, person_id text, local_uid text, name text, created_at text, sync_state text default 'pending', attempts integer default 0, last_error text)"
        );
        db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_delete_queue_target ON delete_queue(ifnull(person_id, ''), ifnull(local_uid, ''), ifnull(name, ''))");
        db.execSQL(
                "create table faculty_attendance_queue " +
                        "(id integer primary key autoincrement, lecture_id integer, person_id text, student_name text, " +
                        "class_section text, timestamp text, status text default 'present', confidence real, image blob, synced integer default 0)"
        );
        db.execSQL(
                "create table faculty_pending_images " +
                        "(id integer primary key autoincrement, lecture_id integer, image_path text, timestamp text, " +
                        "status text default 'pending')"
        );
        db.execSQL(
                "create table if not exists evening_round_verifications " +
                        "(id integer primary key autoincrement, id_key text not null, round_date text not null, created_at text)"
        );
        db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_evening_round_person ON evening_round_verifications(id_key, round_date)");
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion < 8) {
            try {
                db.execSQL("ALTER TABLE person ADD COLUMN local_uid text");
            } catch (Exception ignored) {}
            try {
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_person_local_uid ON person(local_uid)");
            } catch (Exception ignored) {}
            try {
                Cursor res = db.rawQuery("select rowid, local_uid from person", null);
                res.moveToFirst();
                while (!res.isAfterLast()) {
                    long rid = res.getLong(0);
                    String lu = null;
                    try { lu = res.getString(1); } catch (Exception ignored) {}
                    if (lu == null || lu.isEmpty()) {
                        ContentValues cv = new ContentValues();
                        cv.put("local_uid", UUID.randomUUID().toString());
                        db.update("person", cv, "rowid = ?", new String[]{String.valueOf(rid)});
                    }
                    res.moveToNext();
                }
                res.close();
            } catch (Exception ignored) {}
        }
        if (oldVersion < 9) {
            try {
                db.execSQL("ALTER TABLE attendance_queue ADD COLUMN local_uid text");
            } catch (Exception ignored) {}
        }
        if (oldVersion < 10) {
            try { db.execSQL("ALTER TABLE person ADD COLUMN phone text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN department text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN designation text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN shift text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN custom_data text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN synced integer default 1"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN id text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE person ADD COLUMN local_uid text"); } catch (Exception ignored) {}
            try { db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_person_local_uid ON person(local_uid)"); } catch (Exception ignored) {}
        }
        if (oldVersion < 11) {
            try {
                db.execSQL(
                        "create table if not exists delete_queue " +
                                "(id integer primary key autoincrement, person_id text, local_uid text, name text, created_at text)"
                );
            } catch (Exception ignored) {}
        }
        if (oldVersion < 12) {
            try {
                db.execSQL(
                        "create table if not exists attendance_state " +
                                "(id_key text primary key, person_id text, local_uid text, name text, last_status text, last_timestamp text)"
                );
            } catch (Exception ignored) {}
        }
        if (oldVersion < 13) {
            try {
                db.execSQL(
                        "create table if not exists faculty_attendance_queue " +
                                "(id integer primary key autoincrement, lecture_id integer, person_id text, student_name text, " +
                                "class_section text, timestamp text, status text default 'present', confidence real, synced integer default 0)"
                );
            } catch (Exception ignored) {}
        }
        if (oldVersion < 14) {
            try {
                db.execSQL(
                        "create table if not exists faculty_pending_images " +
                                "(id integer primary key autoincrement, lecture_id integer, image_path text, timestamp text, " +
                                "status text default 'pending')"
                );
            } catch (Exception ignored) {}
        }
        if (oldVersion < 15) {
            try {
                db.execSQL("ALTER TABLE faculty_attendance_queue ADD COLUMN image blob");
            } catch (Exception ignored) {}
        }
        if (oldVersion < 16) {
            // Add operational_date column to attendance_state for 6AM-shift boundary tracking
            try {
                db.execSQL("ALTER TABLE attendance_state ADD COLUMN operational_date TEXT");
            } catch (Exception ignored) {}
        }
        if (oldVersion < 17) {
            // Add display_id so Android shows the same sequential number as the web UI
            try {
                db.execSQL("ALTER TABLE person ADD COLUMN display_id integer default 0");
            } catch (Exception ignored) {}
        }
        if (oldVersion < 18) {
            try { db.execSQL("CREATE INDEX IF NOT EXISTS idx_person_id ON person(id)"); } catch (Exception ignored) {}
            try { db.execSQL("CREATE INDEX IF NOT EXISTS idx_person_display_id ON person(display_id)"); } catch (Exception ignored) {}
        }
        if (oldVersion < 19) {
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN sync_state text default 'pending'"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN attempts integer default 0"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN last_error text"); } catch (Exception ignored) {}
            try {
                db.execSQL("DELETE FROM attendance_queue WHERE id NOT IN (SELECT MIN(id) FROM attendance_queue GROUP BY ifnull(person_id, ''), ifnull(local_uid, ''), timestamp)");
            } catch (Exception ignored) {}
            try {
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_attendance_queue_event ON attendance_queue(ifnull(person_id, ''), ifnull(local_uid, ''), timestamp)");
            } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE delete_queue ADD COLUMN sync_state text default 'pending'"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE delete_queue ADD COLUMN attempts integer default 0"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE delete_queue ADD COLUMN last_error text"); } catch (Exception ignored) {}
            try {
                db.execSQL("DELETE FROM delete_queue WHERE id NOT IN (SELECT MIN(id) FROM delete_queue GROUP BY ifnull(person_id, ''), ifnull(local_uid, ''), ifnull(name, ''))");
            } catch (Exception ignored) {}
            try {
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_delete_queue_target ON delete_queue(ifnull(person_id, ''), ifnull(local_uid, ''), ifnull(name, ''))");
            } catch (Exception ignored) {}
        }
        if (oldVersion < 20) {
            try { db.execSQL("ALTER TABLE person ADD COLUMN image_url text"); } catch (Exception ignored) {}
        }
        if (oldVersion < 21) {
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN explicit_status integer default 0"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN previous_status text"); } catch (Exception ignored) {}
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN previous_timestamp text"); } catch (Exception ignored) {}
        }
        if (oldVersion < 22) {
            // Encrypt all existing face templates/photos and queued attendance
            // frames inside the SQLite upgrade transaction.
            encryptExistingColumn(db, "person", "face");
            encryptExistingColumn(db, "person", "templates");
            encryptExistingColumn(db, "attendance_queue", "image");
            encryptExistingColumn(db, "faculty_attendance_queue", "image");
        }
        if (oldVersion < 23) {
            try { db.execSQL("ALTER TABLE attendance_queue ADD COLUMN source_timezone text"); } catch (Exception ignored) {}
        }
        if (oldVersion < 24) {
            try {
                db.execSQL(
                        "create table if not exists evening_round_verifications " +
                                "(id integer primary key autoincrement, id_key text not null, round_date text not null, created_at text)"
                );
                db.execSQL("CREATE UNIQUE INDEX IF NOT EXISTS idx_evening_round_person ON evening_round_verifications(id_key, round_date)");
            } catch (Exception ignored) {}
        }
    }

    private static void encryptExistingColumn(SQLiteDatabase db, String table, String column) {
        try (Cursor cursor = db.rawQuery(
                "SELECT rowid, " + column + " FROM " + table + " WHERE " + column + " IS NOT NULL", null)) {
            while (cursor.moveToNext()) {
                byte[] value = cursor.getBlob(1);
                if (value == null || value.length == 0 || SecureBlobCipher.isEncrypted(value)) continue;
                ContentValues encrypted = new ContentValues();
                encrypted.put(column, SecureBlobCipher.encrypt(value));
                if (db.update(table, encrypted, "rowid = ?", new String[]{String.valueOf(cursor.getLong(0))}) != 1) {
                    throw new IllegalStateException("Unable to encrypt existing " + table + "." + column);
                }
            }
        }
    }

    public long insertPendingImage(int lectureId, String imagePath, String timestamp) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv  = new ContentValues();
        cv.put("lecture_id",  lectureId);
        cv.put("image_path",  imagePath);
        cv.put("timestamp",   timestamp);
        cv.put("status",      "pending");
        return db.insert("faculty_pending_images", null, cv);
    }

    public void updatePendingImageStatus(long id, String status) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv  = new ContentValues();
        cv.put("status", status);
        db.update("faculty_pending_images", cv, "id = ?", new String[]{String.valueOf(id)});
    }

    public java.util.List<long[]> getPendingImages() {
        java.util.List<long[]> list = new java.util.ArrayList<>();
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = db.rawQuery(
                "SELECT id, lecture_id FROM faculty_pending_images WHERE status = 'pending' ORDER BY id ASC", null);
        while (c.moveToNext()) {
            list.add(new long[]{c.getLong(0), c.getLong(1)});
        }
        c.close();
        return list;
    }

    public String getPendingImagePath(long id) {
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = db.rawQuery("SELECT image_path FROM faculty_pending_images WHERE id = ?",
                new String[]{String.valueOf(id)});
        String path = null;
        if (c.moveToFirst()) path = c.getString(0);
        c.close();
        return path;
    }

    public void insertFacultyAttendance(int lectureId, String personId, String studentName,
                                        String classSection, String timestamp, String status, float confidence, Bitmap image) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv  = new ContentValues();
        cv.put("lecture_id",   lectureId);
        cv.put("person_id",    personId);
        cv.put("student_name", studentName);
        cv.put("class_section",classSection);
        cv.put("timestamp",    timestamp);
        cv.put("status",       status);
        cv.put("confidence",   confidence);
        cv.put("synced",       0);
        
        if (image != null) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            image.compress(Bitmap.CompressFormat.JPEG, 60, bos);
            cv.put("image", SecureBlobCipher.encrypt(bos.toByteArray()));
        }
        
        db.insert("faculty_attendance_queue", null, cv);
    }

    public java.util.List<android.util.Pair<Integer, com.google.gson.JsonObject>> getUnsyncedFacultyAttendance() {
        java.util.List<android.util.Pair<Integer, com.google.gson.JsonObject>> list = new java.util.ArrayList<>();
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = null;
        try {
            c = db.rawQuery("SELECT id, lecture_id, person_id, student_name, timestamp, status, confidence, image FROM faculty_attendance_queue WHERE synced = 0", null);
            while (c != null && c.moveToNext()) {
                int rowId = c.getInt(0);
                com.google.gson.JsonObject rec = new com.google.gson.JsonObject();
                rec.addProperty("lecture_id",  c.getInt(1));
                rec.addProperty("person_id",   c.getString(2));
                rec.addProperty("student_name",c.getString(3));
                rec.addProperty("timestamp",   c.getString(4));
                rec.addProperty("status",      c.getString(5));
                rec.addProperty("confidence",  c.getFloat(6));
                
                byte[] imgBlob = SecureBlobCipher.decrypt(c.getBlob(7));
                if (imgBlob != null && imgBlob.length > 0) {
                    String b64 = "data:image/jpeg;base64," + android.util.Base64.encodeToString(imgBlob, android.util.Base64.NO_WRAP);
                    rec.addProperty("image", b64);
                }

                list.add(new android.util.Pair<>(rowId, rec));
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) try { c.close(); } catch (Exception ignored) {}
        }
        return list;
    }

    public void markFacultyAttendanceSynced(int rowId) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv  = new ContentValues();
        cv.put("synced", 1);
        db.update("faculty_attendance_queue", cv, "id = ?", new String[]{String.valueOf(rowId)});
    }

    public int getUnsyncedFacultyCount() {
        try {
            SQLiteDatabase db = this.getReadableDatabase();
            Cursor c = db.rawQuery("SELECT COUNT(*) FROM faculty_attendance_queue WHERE synced = 0", null);
            int count = 0;
            if (c != null && c.moveToFirst()) count = c.getInt(0);
            if (c != null) c.close();
            return count;
        } catch (Exception ignored) {
            return 0;
        }
    }

    private String ensureLocalUid(String localUid) {
        if (localUid != null && !localUid.isEmpty()) return localUid;
        return UUID.randomUUID().toString();
    }

    private void insertPersonInternal(String localUid, String id, String name, Bitmap face, byte[] templates, String phone, String department, String designation, String shift, String customData, boolean synced, int displayId) {

        String existingLocalUid = null;
        boolean exists = false;
        
        synchronized (personList) {
            if (id != null && !id.isEmpty()) {
                for (int i = 0; i < personList.size(); i++) {
                    Person p = personList.get(i);
                    if (p.id != null && p.id.equals(id)) {
                        exists = true;
                        existingLocalUid = p.localUid;
                        personList.remove(i);
                        break;
                    }
                }
                // Backend IDs are the canonical identity. Comparing every
                // template against the growing gallery here made a 500-person
                // first sync quadratic and could merge two distinct records.
            } else if (localUid != null && !localUid.isEmpty()) {
                for (int i = 0; i < personList.size(); i++) {
                    Person p = personList.get(i);
                    if (p.localUid != null && p.localUid.equals(localUid)) {
                        exists = true;
                        existingLocalUid = p.localUid;
                        personList.remove(i);
                        break;
                    }
                }
            } else if (templates != null) {
                for (int i = 0; i < personList.size(); i++) {
                    Person p = personList.get(i);
                    if (p.templates != null && Arrays.equals(p.templates, templates)) {
                        exists = true;
                        existingLocalUid = p.localUid;
                        if ((p.id != null && !p.id.isEmpty()) && (id == null || id.isEmpty())) {
                            id = p.id;
                        }
                        personList.remove(i);
                        break;
                    }
                }
            }
        }

        byte[] faceJpg = null;
        if (face != null && !face.isRecycled()) {
            // Use JPEG instead of PNG for 70-80% smaller database and memory footprint
            ByteArrayOutputStream byteArrayOutputStream = new ByteArrayOutputStream();
            face.compress(Bitmap.CompressFormat.JPEG, 80, byteArrayOutputStream);
            faceJpg = byteArrayOutputStream.toByteArray();
            try { byteArrayOutputStream.close(); } catch (Exception ignored) {}
        }

        String effectiveLocalUid = ensureLocalUid(existingLocalUid != null ? existingLocalUid : localUid);

        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("local_uid", effectiveLocalUid);
        contentValues.put("id", id);
        contentValues.put("name", name);
        // A metadata/template-only cloud sync must retain the existing photo.
        // New remote rows may intentionally have no photo to keep a 500+ person
        // sync response small; recognition only requires the template.
        if (faceJpg != null || !exists) contentValues.put("face", SecureBlobCipher.encrypt(faceJpg));
        if (templates != null || !exists) contentValues.put("templates", SecureBlobCipher.encrypt(templates));
        contentValues.put("phone", phone);
        contentValues.put("department", department);
        contentValues.put("designation", designation);
        contentValues.put("shift", shift);
        contentValues.put("custom_data", customData);
        contentValues.put("synced", synced ? 1 : 0);
        contentValues.put("display_id", displayId);

        if (exists) {
            if (id != null && !id.isEmpty()) {
                int updated = db.update("person", contentValues, "id = ?", new String[]{id});
                if (updated == 0) {
                    db.update("person", contentValues, "local_uid = ?", new String[]{effectiveLocalUid});
                }
            } else {
                db.update("person", contentValues, "local_uid = ?", new String[]{effectiveLocalUid});
            }
        } else {
            long res = db.insert("person", null, contentValues);
            if (res == -1) {
                db.update("person", contentValues, "local_uid = ?", new String[]{effectiveLocalUid});
            }
        }

        Person p = new Person(effectiveLocalUid, id, name, templates, phone, department, designation, shift, customData, face);
        p.synced = synced;
        p.displayId = displayId;

        synchronized (personList) {
            personList.add(p);
        }
    }

    public void updatePersonTemplates(String localUid, byte[] templates) {
        if (localUid == null || localUid.isEmpty() || templates == null) return;
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("templates", SecureBlobCipher.encrypt(templates));
            db.update("person", cv, "local_uid = ?", new String[]{localUid});
        } catch (Exception ignored) {}
    }

    /** Group a roster download into one SQLite transaction. */
    public boolean beginPersonBatch() {
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            if (!db.inTransaction()) db.beginTransaction();
            return db.inTransaction();
        } catch (Exception ignored) {
            return false;
        }
    }

    public void commitPersonBatch(boolean started) {
        if (!started) return;
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            if (db.inTransaction()) db.setTransactionSuccessful();
        } catch (Exception ignored) {
        } finally {
            try {
                SQLiteDatabase db = this.getWritableDatabase();
                if (db.inTransaction()) db.endTransaction();
            } catch (Exception ignored) {}
        }
    }

    /** Insert or update a person downloaded from the server, including their display_id. */
    public void insertPerson(String id, String name, Bitmap face, byte[] templates, String phone, String department, String designation, String shift, String customData, boolean synced, int displayId) {
        insertPersonInternal(null, id, name, face, templates, phone, department, designation, shift, customData, synced, displayId);
    }

    /** Backward-compat overload — display_id defaults to 0 (will be overwritten on next sync) */
    public void insertPerson(String id, String name, Bitmap face, byte[] templates, String phone, String department, String designation, String shift, String customData, boolean synced) {
        insertPersonInternal(null, id, name, face, templates, phone, department, designation, shift, customData, synced, 0);
    }

    public String insertLocalPerson(String name, Bitmap face, byte[] templates, String phone, String department, String designation, String shift, String customData) {
        String localUid = ensureLocalUid(null);
        insertPersonInternal(localUid, "", name, face, templates, phone, department, designation, shift, customData, false, 0);
        return localUid;
    }

    public void insertPerson(String name, Bitmap face, byte[] templates, String phone, String department, String designation, String shift, boolean synced) {
        insertPersonInternal(null, "", name, face, templates, phone, department, designation, shift, "", synced, 0);
    }

    public void insertPerson(String name, Bitmap face, byte[] templates, String phone, String department, String designation, boolean synced) {
        insertPerson(name, face, templates, phone, department, designation, "", synced);
    }
    
    // Overload for backward compatibility (defaults to synced=true)
    public void insertPerson (String name, Bitmap face, byte[] templates, String phone, String department, String designation) {
        insertPerson(name, face, templates, phone, department, designation, true);
    }

    public void updatePersonStatus(String name, boolean synced) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("synced", synced ? 1 : 0);
        db.update("person", contentValues, "name = ?", new String[]{name});
        
        synchronized (personList) {
            for (Person p : personList) {
                if (p.name.equals(name)) {
                    p.synced = synced;
                    break;
                }
            }
        }
    }

    public void updatePersonStatusById(String id, boolean synced) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("synced", synced ? 1 : 0);
        db.update("person", contentValues, "id = ?", new String[]{id});

        synchronized (personList) {
            for (Person p : personList) {
                if (p.id != null && p.id.equals(id)) {
                    p.synced = synced;
                    break;
                }
            }
        }
    }

    public int getPersonCount() {
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor cur = null;
        try {
            cur = db.rawQuery("SELECT count(*) FROM person", null);
            if (cur.moveToFirst()) return cur.getInt(0);
        } catch (Exception ignored) {
        } finally {
            if (cur != null) cur.close();
        }
        return 0;
    }

    public void clearPersonFaceByLocalUid(String localUid) {
        if (localUid == null || localUid.isEmpty()) return;
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.putNull("face");
            cv.putNull("templates");
            cv.putNull("image_url");
            cv.put("synced", 1);
            db.update("person", cv, "local_uid = ?", new String[]{localUid});

            synchronized (personList) {
                for (Person p : personList) {
                    if (p.localUid != null && p.localUid.equals(localUid)) {
                        p.setTemplates(null);
                        p.synced = true;
                        break;
                    }
                }
            }
        } catch (Exception ignored) {}
    }

    public void updatePersonFaceByLocalUid(String localUid, Bitmap face, byte[] templates) {
        updatePersonFaceByLocalUid(localUid, face, templates, false);
    }

    public void updatePersonFaceByLocalUid(String localUid, Bitmap face, byte[] templates, boolean synced) {
        if (localUid == null || localUid.isEmpty()) return;
        if (face == null || templates == null) {
            clearPersonFaceByLocalUid(localUid);
            return;
        }

        byte[] faceJpg = null;
        if (!face.isRecycled()) {
            ByteArrayOutputStream byteArrayOutputStream = new ByteArrayOutputStream();
            face.compress(Bitmap.CompressFormat.JPEG, 80, byteArrayOutputStream);
            faceJpg = byteArrayOutputStream.toByteArray();
            try { byteArrayOutputStream.close(); } catch (Exception ignored) {}
        }

        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("face", SecureBlobCipher.encrypt(faceJpg));
        contentValues.put("templates", SecureBlobCipher.encrypt(templates));
        contentValues.put("synced", synced ? 1 : 0);

        db.update("person", contentValues, "local_uid = ?", new String[]{localUid});

        synchronized (personList) {
            for (Person p : personList) {
                if (p.localUid != null && p.localUid.equals(localUid)) {
                    p.setTemplates(templates);
                    p.synced = synced;
                    break;
                }
            }
        }
    }

    /** Store the lightweight server image reference and invalidate a stale local photo. */
    public void updatePersonImageUrlById(String id, String imageUrl) {
        if (id == null || id.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        Cursor cursor = null;
        try {
            cursor = db.rawQuery("select image_url from person where id = ? limit 1", new String[]{id});
            String existing = cursor.moveToFirst() ? cursor.getString(0) : null;
            if (java.util.Objects.equals(existing, imageUrl)) return;

            ContentValues values = new ContentValues();
            if (imageUrl == null || imageUrl.isEmpty()) values.putNull("image_url");
            else values.put("image_url", imageUrl);
            // The versioned URL changes when the server record changes. Clear
            // the old thumbnail so the next visible bind fetches fresh data.
            // On the v19 -> v20 migration there is no previous URL, so retain
            // the photo already stored by older app versions.
            if (existing != null) values.putNull("face");
            db.update("person", values, "id = ?", new String[]{id});
        } catch (Exception ignored) {
        } finally {
            if (cursor != null) cursor.close();
        }
    }

    public String getPersonImageUrl(String localUid) {
        if (localUid == null || localUid.isEmpty()) return null;
        SQLiteDatabase db = this.getReadableDatabase();
        try (Cursor cursor = db.rawQuery(
                "select image_url from person where local_uid = ? limit 1",
                new String[]{localUid})) {
            return cursor.moveToFirst() ? cursor.getString(0) : null;
        } catch (Exception ignored) {
            return null;
        }
    }

    /** Save a remotely loaded photo without changing sync or recognition state. */
    public void updatePersonPhotoByLocalUid(String localUid, Bitmap face) {
        if (localUid == null || localUid.isEmpty() || face == null || face.isRecycled()) return;
        try {
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            face.compress(Bitmap.CompressFormat.JPEG, 80, output);
            ContentValues values = new ContentValues();
            values.put("face", SecureBlobCipher.encrypt(output.toByteArray()));
            this.getWritableDatabase().update("person", values, "local_uid = ?", new String[]{localUid});
            output.close();
        } catch (Exception | OutOfMemoryError ignored) {}
    }

    public void updatePersonIdByName(String name, String id) {
        if (name == null || name.isEmpty() || id == null || id.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("id", id);

        db.update("person", contentValues, "name = ? AND (id IS NULL OR id = '')", new String[]{name});

        synchronized (personList) {
            for (Person p : personList) {
                if (p.name != null && p.name.equals(name) && (p.id == null || p.id.isEmpty())) {
                    p.id = id;
                    break;
                }
            }
        }
    }

    public void updatePersonAfterSyncByLocalUid(String localUid, String id) {
        if (localUid == null || localUid.isEmpty() || id == null || id.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("id", id);
        contentValues.put("synced", 1);
        db.update("person", contentValues, "local_uid = ?", new String[]{localUid});

        // Immediately backfill the official backend ID into pending attendance punches and state
        try {
            ContentValues qCv = new ContentValues();
            qCv.put("person_id", id);
            db.update("attendance_queue", qCv, "local_uid = ? AND (person_id IS NULL OR person_id = '' OR person_id LIKE 'local:%')", new String[]{localUid});

            // Update attendance_state: fix both person_id column AND id_key primary key.
            // Without this, the row stays as "lu:<localUid>" but future lookups use "pid:<id>",
            // causing the state to appear empty and resetting every offline punch to CHECK_IN.
            String luKey = "lu:" + localUid;
            String pidKey = "pid:" + id;
            Cursor stCur = db.rawQuery("SELECT id_key FROM attendance_state WHERE id_key = ? LIMIT 1", new String[]{luKey});
            if (stCur.moveToFirst()) {
                // Row exists under lu: key — we must delete and re-insert under pid: key
                // (SQLite does not support UPDATE of a PRIMARY KEY in place reliably)
                stCur.close();
                // Fetch existing row data
                Cursor rowCur = db.rawQuery(
                        "SELECT local_uid, name, last_status, last_timestamp, operational_date FROM attendance_state WHERE id_key = ? LIMIT 1",
                        new String[]{luKey});
                if (rowCur.moveToFirst()) {
                    ContentValues migrateCV = new ContentValues();
                    migrateCV.put("id_key", pidKey);
                    migrateCV.put("person_id", id);
                    migrateCV.put("local_uid", rowCur.getString(0));
                    migrateCV.put("name", rowCur.getString(1));
                    migrateCV.put("last_status", rowCur.getString(2));
                    migrateCV.put("last_timestamp", rowCur.getString(3));
                    int odIdx = rowCur.getColumnIndex("operational_date");
                    if (odIdx >= 0) migrateCV.put("operational_date", rowCur.getString(odIdx));
                    rowCur.close();
                    db.delete("attendance_state", "id_key = ?", new String[]{luKey});
                    db.insertWithOnConflict("attendance_state", null, migrateCV, SQLiteDatabase.CONFLICT_REPLACE);
                } else {
                    rowCur.close();
                    // Fallback: just update person_id column
                    ContentValues sCv = new ContentValues();
                    sCv.put("person_id", id);
                    db.update("attendance_state", sCv, "id_key = ?", new String[]{luKey});
                }
            } else {
                stCur.close();
                // No lu: row — just update by local_uid column in case it exists differently
                ContentValues sCv = new ContentValues();
                sCv.put("person_id", id);
                db.update("attendance_state", sCv, "local_uid = ? AND (person_id IS NULL OR person_id = '' OR person_id LIKE 'local:%')", new String[]{localUid});
            }
        } catch (Exception ignored) {}

        synchronized (personList) {
            for (Person p : personList) {
                if (p.localUid != null && p.localUid.equals(localUid)) {
                    p.id = id;
                    p.synced = true;
                    break;
                }
            }
        }
    }

    public void updatePersonAfterSyncByLocalUid(String localUid, String id, int displayId) {
        updatePersonAfterSyncByLocalUid(localUid, id);
        if (displayId > 0 && localUid != null) {
            try {
                SQLiteDatabase db = this.getWritableDatabase();
                ContentValues cv = new ContentValues();
                cv.put("display_id", displayId);
                db.update("person", cv, "local_uid = ?", new String[]{localUid});
            } catch (Exception ignored) {}
            synchronized (personList) {
                for (Person p : personList) {
                    if (p.localUid != null && p.localUid.equals(localUid)) {
                        p.displayId = displayId;
                        break;
                    }
                }
            }
        }
    }

    public void updatePersonStatusByLocalUid(String localUid, boolean synced) {
        if (localUid == null || localUid.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("synced", synced ? 1 : 0);
        db.update("person", contentValues, "local_uid = ?", new String[]{localUid});

        synchronized (personList) {
            for (Person p : personList) {
                if (p.localUid != null && p.localUid.equals(localUid)) {
                    p.synced = synced;
                    break;
                }
            }
        }
    }

    public void updatePerson(String id, String name, String phone, String department, String designation, String shift, String customData) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues contentValues = new ContentValues();
        contentValues.put("phone", phone);
        contentValues.put("department", department);
        contentValues.put("designation", designation);
        contentValues.put("shift", shift);
        contentValues.put("custom_data", customData);

        if (id != null && !id.isEmpty()) {
             db.update("person", contentValues, "id = ?", new String[]{id});
        } else {
             db.update("person", contentValues, "name = ?", new String[]{name});
        }

        // Update in-memory list
        synchronized (personList) {
            for (Person p : personList) {
                if (id != null && !id.isEmpty() && p.id != null && p.id.equals(id)) {
                    p.phone = phone;
                    p.department = department;
                    p.designation = designation;
                    p.shift = shift;
                    p.customData = customData;
                    break;
                } else if (p.name.equals(name)) {
                    p.phone = phone;
                    p.department = department;
                    p.designation = designation;
                    p.shift = shift;
                    p.customData = customData;
                    break;
                }
            }
        }
    }

    public void updatePerson(String name, String phone, String department, String designation) {
        updatePerson("", name, phone, department, designation, "", "");
    }

    /** Apply lightweight metadata received over the authenticated vendor socket. */
    public void applyRealtimePerson(String id, String name, String phone, String department,
                                    String designation, String shift, String customData,
                                    int displayId) {
        if (id == null || id.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues values = new ContentValues();
        values.put("name", name != null ? name : "");
        values.put("phone", phone != null ? phone : "");
        values.put("department", department != null ? department : "");
        values.put("designation", designation != null ? designation : "");
        values.put("shift", shift != null ? shift : "");
        values.put("custom_data", customData != null ? customData : "");
        values.put("display_id", displayId);
        db.update("person", values, "id = ?", new String[]{id});

        synchronized (personList) {
            for (Person p : personList) {
                if (id.equals(p.id)) {
                    p.name = name != null ? name : "";
                    p.phone = phone != null ? phone : "";
                    p.department = department != null ? department.intern() : "";
                    p.designation = designation != null ? designation.intern() : "";
                    p.shift = shift != null ? shift.intern() : "";
                    p.customData = customData != null ? customData : "";
                    p.displayId = displayId;
                    break;
                }
            }
        }
    }

    /** Update a server-managed serial without replacing face recognition data. */
    public void updatePersonDisplayId(String id, int displayId) {
        if (id == null || id.isEmpty()) return;
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues values = new ContentValues();
        values.put("display_id", displayId);
        db.update("person", values, "id = ?", new String[]{id});

        synchronized (personList) {
            for (Person p : personList) {
                if (id.equals(p.id)) {
                    p.displayId = displayId;
                    break;
                }
            }
        }
    }

    public Integer deletePerson (String name) {
        synchronized (personList) {
            for (int i = 0; i < personList.size(); i++) {
                if (personList.get(i).name != null && personList.get(i).name.equals(name)) {
                    personList.remove(i);
                    i--;
                }
            }
        }

        SQLiteDatabase db = this.getWritableDatabase();
        return db.delete("person",
                "name = ? ",
                new String[] { name });
    }

    public Integer deletePersonById (String id) {
        if (id == null || id.isEmpty()) return 0;
        synchronized (personList) {
            for (int i = 0; i < personList.size(); i++) {
                Person p = personList.get(i);
                if ((p.id != null && p.id.equals(id)) || (p.localUid != null && p.localUid.equals(id))) {
                    personList.remove(i);
                    i--;
                }
            }
        }

        SQLiteDatabase db = this.getWritableDatabase();
        return db.delete("person",
                "id = ? OR local_uid = ?",
                new String[] { id, id });
    }

    public Integer deletePersonByLocalUid(String localUid) {
        if (localUid == null || localUid.isEmpty()) return 0;
        synchronized (personList) {
            for (int i = 0; i < personList.size(); i++) {
                Person p = personList.get(i);
                if (p.localUid != null && p.localUid.equals(localUid)) {
                    personList.remove(i);
                    i--;
                }
            }
        }

        SQLiteDatabase db = this.getWritableDatabase();
        return db.delete("person",
                "local_uid = ?",
                new String[] { localUid });
    }

    public Integer clearDB () {
        synchronized (personList) {
            personList.clear();
        }

        SQLiteDatabase db = this.getWritableDatabase();
        db.execSQL("delete from person");
        return 0;
    }

    public void loadPerson() {
        // Collect into a local list first; then swap atomically under the lock
        // so readers never see a partially-cleared personList.
        java.util.List<Person> newList = new java.util.ArrayList<>();
        java.util.Map<String, Integer> idMap = new java.util.HashMap<>();

        SQLiteDatabase db = this.getReadableDatabase();
        // Never include the face BLOB in a roster load. A SELECT * forces
        // SQLite/CursorWindow to materialize every enrolled photo even though
        // list and recognition screens only need metadata and templates.
        Cursor res = db.rawQuery(
                "select rowid, local_uid, id, name, templates, phone, department, " +
                        "designation, shift, custom_data, synced, display_id from person " +
                        "order by case when display_id > 0 then display_id else 2147483647 end, rowid",
                null);
        res.moveToFirst();

        while(res.isAfterLast() == false){
            String name = res.getString(res.getColumnIndexOrThrow("name"));
            byte[] templates = null;
            try { templates = SecureBlobCipher.decrypt(res.getBlob(res.getColumnIndexOrThrow("templates"))); } catch (Exception ignored) {}
            
            /* 
               In server-side detection mode (AttendX), templates might be null 
               but we still want to show the student in the list.
            */
            // if (templates == null) {
            //     res.moveToNext();
            //     continue;
            // }
            
            String localUid = "";
            int localUidIdx = res.getColumnIndex("local_uid");
            if (localUidIdx != -1) localUid = res.getString(localUidIdx);
            if (localUid == null || localUid.isEmpty()) {
                try {
                    long rid = res.getLong(res.getColumnIndexOrThrow("rowid"));
                    String newUid = UUID.randomUUID().toString();
                    ContentValues cv = new ContentValues();
                    cv.put("local_uid", newUid);
                    db.update("person", cv, "rowid = ?", new String[]{String.valueOf(rid)});
                    localUid = newUid;
                } catch (Exception ignored) {}
            }

            String id = "";
            int idIdx = res.getColumnIndex("id");
            if (idIdx != -1) id = res.getString(idIdx);

            // Read display_id — the sequential number that matches the web UI
            int displayId = 0;
            int displayIdIdx = res.getColumnIndex("display_id");
            if (displayIdIdx != -1) displayId = res.getInt(displayIdIdx);

            // Handle potentially missing columns if something went wrong with upgrade, though unlikely
            String phone = "";
            String department = "";
            String designation = "";
            
            int phoneIdx = res.getColumnIndex("phone");
            if (phoneIdx != -1) phone = res.getString(phoneIdx);
            
            int deptIdx = res.getColumnIndex("department");
            if (deptIdx != -1) department = res.getString(deptIdx);
            
            int desigIdx = res.getColumnIndex("designation");
            if (desigIdx != -1) designation = res.getString(desigIdx);
            
            String shift = "";
            int shiftIdx = res.getColumnIndex("shift");
            if (shiftIdx != -1) shift = res.getString(shiftIdx);
            
            String customData = "";
            int customDataIdx = res.getColumnIndex("custom_data");
            if (customDataIdx != -1) customData = res.getString(customDataIdx);
            
            boolean synced = true;
            int syncedIdx = res.getColumnIndex("synced");
            if (syncedIdx != -1) synced = res.getInt(syncedIdx) == 1;

            // MEMORY OPTIMIZATION: Do not load full bitmap into RAM for identification list.
            // person.face will remain null in the main list. 
            // The photo is loaded from DB only when needed by adapters.
            Person person = new Person(localUid, id, name, templates, phone, department, designation, shift, customData, null);
            person.synced = synced;
            person.displayId = displayId;

            // Deduplicate into the local list using a Set for O(1) lookups
            // We use a simple composite key or just track what we've already added.
            // Since we are building newList from scratch, we can just use a Map to keep track.
            // Using Map<String, Integer> to store the index of existing person for potential updates.
            // Key: prefer id if exists, else localUid.
            
            String lookupKey = (id != null && !id.isEmpty()) ? id : localUid;
            if (lookupKey != null && !lookupKey.isEmpty()) {
                if (idMap.containsKey(lookupKey)) {
                    int existingIdx = idMap.get(lookupKey);
                    Person p = newList.get(existingIdx);
                    // If stored entry doesn't have an ID but this one does, or templates changed, update it
                    boolean shouldUpdate = (id != null && !id.isEmpty() && (p.id == null || p.id.isEmpty()));
                    if (shouldUpdate) {
                        newList.set(existingIdx, person);
                    }
                } else {
                    idMap.put(lookupKey, newList.size());
                    newList.add(person);
                }
            } else {
                // Should not happen with ensureLocalUid, but handle just in case
                newList.add(person);
            }

            res.moveToNext();
        }
        res.close();

        // Atomic swap: clear + addAll under a single lock so no thread
        // observes an empty personList mid-reload.
        synchronized (personList) {
            personList.clear();
            personList.addAll(newList);
        }
    }

    public boolean personExists(String name) {
        for (Person p : personList) {
            if (p.name.equals(name)) return true;
        }
        return false;
    }

    public Bitmap getPersonFace(String localUid) {
        if (localUid == null || localUid.isEmpty()) return null;
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor res = null;
        try {
            res = db.rawQuery("select face from person where local_uid = ? limit 1", new String[]{localUid});
            if (res.moveToFirst()) {
                byte[] faceJpg = SecureBlobCipher.decrypt(res.getBlob(0));
                if (faceJpg != null) {
                    return BitmapFactory.decodeByteArray(faceJpg, 0, faceJpg.length);
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (res != null) res.close();
        }
        return null;
    }

    /** Decode a bounded bitmap for list rows without allocating the full photo. */
    public Bitmap getPersonFaceThumbnail(String localUid, int maxDimension) {
        if (localUid == null || localUid.isEmpty()) return null;
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor res = null;
        try {
            res = db.rawQuery("select face from person where local_uid = ? limit 1", new String[]{localUid});
            if (!res.moveToFirst()) return null;
            byte[] faceJpg = SecureBlobCipher.decrypt(res.getBlob(0));
            if (faceJpg == null || faceJpg.length == 0) return null;

            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(faceJpg, 0, faceJpg.length, bounds);
            int target = Math.max(64, maxDimension);
            int sample = 1;
            while (bounds.outWidth / (sample * 2) >= target && bounds.outHeight / (sample * 2) >= target) {
                sample *= 2;
            }
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = sample;
            options.inPreferredConfig = Bitmap.Config.RGB_565;
            return BitmapFactory.decodeByteArray(faceJpg, 0, faceJpg.length, options);
        } catch (Exception | OutOfMemoryError ignored) {
            return null;
        } finally {
            if (res != null) res.close();
        }
    }

    // --- Offline Attendance Queue Methods ---

    public long insertAttendanceQueue(String personId, String name, String timestamp, String status, Bitmap image, boolean isLate) {
        return insertAttendanceQueue(personId, null, name, timestamp, status, image, isLate);
    }

    public long insertAttendanceQueue(String personId, String localUid, String name, String timestamp, String status, Bitmap image, boolean isLate) {
        return insertAttendanceQueue(personId, localUid, name, timestamp, status, image, isLate, false);
    }

    public long insertAttendanceQueue(String personId, String localUid, String name, String timestamp, String status, Bitmap image, boolean isLate, boolean explicitStatus) {
        byte[] imageJpeg = null;
        if (image != null && !image.isRecycled()) {
            try {
                ByteArrayOutputStream output = new ByteArrayOutputStream();
                image.compress(Bitmap.CompressFormat.JPEG, 60, output);
                imageJpeg = output.toByteArray();
            } catch (Exception | OutOfMemoryError ignored) {}
        }
        return insertAttendanceQueueJpeg(personId, localUid, name, timestamp, status, imageJpeg, isLate, explicitStatus);
    }

    public long insertAttendanceQueueJpeg(String personId, String localUid, String name, String timestamp, String status, byte[] imageJpeg, boolean isLate) {
        return insertAttendanceQueueJpeg(personId, localUid, name, timestamp, status, imageJpeg, isLate, false);
    }

    public long insertAttendanceQueueJpeg(String personId, String localUid, String name, String timestamp, String status, byte[] imageJpeg, boolean isLate, boolean explicitStatus) {
        SQLiteDatabase db = this.getWritableDatabase();
        String effectivePersonId = personId;
        if ((effectivePersonId == null || effectivePersonId.isEmpty() || effectivePersonId.startsWith("local:")) && localUid != null && !localUid.isEmpty()) {
            effectivePersonId = resolvePersonId(localUid, name);
        }
        if (effectivePersonId != null && effectivePersonId.startsWith("local:")) {
            effectivePersonId = null;
        }
        ContentValues contentValues = new ContentValues();
        contentValues.put("person_id", effectivePersonId);
        contentValues.put("local_uid", localUid);
        contentValues.put("name", name);
        contentValues.put("timestamp", timestamp);
        contentValues.put("status", status);
        contentValues.put("is_late", isLate ? 1 : 0);
        contentValues.put("explicit_status", explicitStatus ? 1 : 0);
        contentValues.put("source_timezone", TimeZone.getDefault().getID());
        String previousStatus = getAttendanceStateStatus(effectivePersonId, localUid, name);
        String previousTimestamp = getLastAttendanceTimestamp(effectivePersonId, localUid, name);
        contentValues.put("previous_status", previousStatus);
        contentValues.put("previous_timestamp", previousTimestamp);
        contentValues.put("sync_state", "pending");
        contentValues.put("attempts", 0);
        contentValues.putNull("last_error");

        if (imageJpeg != null && imageJpeg.length > 0) {
            contentValues.put("image", SecureBlobCipher.encrypt(imageJpeg));
        }

        long rowId = db.insertWithOnConflict("attendance_queue", null, contentValues, SQLiteDatabase.CONFLICT_IGNORE);
        if (rowId == -1) {
            Cursor existing = null;
            try {
                existing = db.rawQuery(
                        "SELECT id FROM attendance_queue WHERE ifnull(person_id, '') = ifnull(?, '') AND ifnull(local_uid, '') = ifnull(?, '') AND timestamp = ? LIMIT 1",
                        new String[]{effectivePersonId, localUid, timestamp});
                if (existing.moveToFirst()) rowId = existing.getLong(0);
            } catch (Exception ignored) {
            } finally {
                if (existing != null) existing.close();
            }
        }
        upsertAttendanceState(effectivePersonId, localUid, name, status, timestamp);
        return rowId;
    }

    public String predictNextAttendanceStatus(String personId, String localUid) {
        return predictNextAttendanceStatus(personId, localUid, null);
    }

    /**
     * Determines the next attendance action (CHECK_IN or CHECK_OUT) for a person.
     *
     * <p>Operational day boundary: 06:00 AM local time.
     *   - Shift window: 06:00 AM today → 05:59:59 AM tomorrow.
     *   - Any timestamp T belongs to operational date = date(T − 6 hours).
     *
     * <p>Rule: If the person's last punch was on a DIFFERENT operational day than now,
     * the next action must be CHECK_IN (start of new shift), regardless of the previous
     * status (handles the "forgot to check out" case).
     */
    public String predictNextAttendanceStatus(String personId, String localUid, String name) {
        return predictNextAttendanceStatus(personId, localUid, name, false);
    }

    public String predictNextAttendanceStatus(String personId, String localUid, String name, boolean hostelMode) {
        // Fetch stored state (status + operational_date)
        String[] stateRow = getAttendanceStateRow(personId, localUid, name);
        String lastStatus = stateRow != null ? stateRow[0] : null;
        String lastOpDate = stateRow != null ? stateRow[1] : null;

        // If no stored state, fall back to attendance_queue history
        if (lastStatus == null || lastStatus.isEmpty()) {
            lastStatus = getLastAttendanceStatus(personId, localUid, name);
            lastOpDate = null; // no operational_date in queue; treat as different day
        }

        if (hostelMode) {
            // Hostel residents can stay CHECK_IN or CHECK_OUT across calendar days.
            if ("CHECK_IN".equalsIgnoreCase(lastStatus)) return "CHECK_OUT";
            return "CHECK_IN";
        }

        String todayOpDate = getOperationalDate(System.currentTimeMillis());

        // If last punch was on a different operational day → must CHECK_IN (new shift)
        if (lastOpDate == null || !lastOpDate.equals(todayOpDate)) {
            return "CHECK_IN";
        }

        // Same operational day: toggle
        if ("CHECK_IN".equalsIgnoreCase(lastStatus)) return "CHECK_OUT";
        return "CHECK_IN";
    }

    public boolean hasEveningVerification(String personId, String localUid, String name, String roundDate) {
        if (roundDate == null || roundDate.trim().isEmpty()) return false;
        String key = makeAttendanceStateKey(personId, localUid, name);
        if (key == null) return false;
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = null;
        try {
            c = db.rawQuery(
                    "SELECT 1 FROM evening_round_verifications WHERE id_key = ? AND round_date = ? LIMIT 1",
                    new String[]{key, roundDate.trim()}
            );
            return c.moveToFirst();
        } catch (Exception e) {
            return false;
        } finally {
            if (c != null) c.close();
        }
    }

    public void recordEveningVerification(String personId, String localUid, String name, String roundDate) {
        if (roundDate == null || roundDate.trim().isEmpty()) return;
        String key = makeAttendanceStateKey(personId, localUid, name);
        if (key == null) return;
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            ContentValues cv = new ContentValues();
            cv.put("id_key", key);
            cv.put("round_date", roundDate.trim());
            cv.put("created_at", String.valueOf(System.currentTimeMillis()));
            db.insertWithOnConflict("evening_round_verifications", null, cv, SQLiteDatabase.CONFLICT_IGNORE);
        } catch (Exception ignored) {}
    }

    public void clearEveningVerification(String personId, String localUid, String name, String roundDate) {
        if (roundDate == null || roundDate.trim().isEmpty()) return;
        String key = makeAttendanceStateKey(personId, localUid, name);
        if (key == null) return;
        try {
            SQLiteDatabase db = this.getWritableDatabase();
            db.delete("evening_round_verifications", "id_key = ? AND round_date = ?", new String[]{key, roundDate.trim()});
        } catch (Exception ignored) {}
    }

    public String getLastAttendanceStatus(String personId, String localUid, String name) {
        String fromState = getAttendanceStateStatus(personId, localUid, name);
        if (fromState != null && !fromState.isEmpty()) return fromState;
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = null;
        try {
            String sql;
            String[] args;
            if (personId != null && !personId.isEmpty()) {
                sql = "select status from attendance_queue where person_id = ? and status is not null and trim(status) != '' order by timestamp desc, id desc limit 1";
                args = new String[]{personId};
            } else if (localUid != null && !localUid.isEmpty()) {
                sql = "select status from attendance_queue where local_uid = ? and status is not null and trim(status) != '' order by timestamp desc, id desc limit 1";
                args = new String[]{localUid};
            } else {
                return null;
            }
            c = db.rawQuery(sql, args);
            if (c.moveToFirst()) {
                String s = c.getString(0);
                return normalizeAttendanceStatus(s);
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) {
                try { c.close(); } catch (Exception ignored) {}
            }
        }
        return null;
    }

    public String getLastAttendanceTimestamp(String personId, String localUid, String name) {
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = null;
        try {
            String key = makeAttendanceStateKey(personId, localUid, name);
            if (key == null) return null;
            c = db.rawQuery("select last_timestamp from attendance_state where id_key = ? limit 1", new String[]{key});
            if (c.moveToFirst()) {
                return c.getString(0);
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) {
                try { c.close(); } catch (Exception ignored) {}
            }
        }
        return null;
    }

    public void upsertAttendanceState(String personId, String localUid, String name, String status, String timestamp) {
        SQLiteDatabase db = this.getWritableDatabase();
        // Resolve the primary key — prefer pid: when available
        String key = resolveAttendanceStateKey(db, personId, localUid);
        if (key == null) key = makeAttendanceStateKey(personId, localUid, name);
        if (key == null) return;

        // Compute which operational day this punch belongs to
        String opDate;
        try {
            if (timestamp != null && !timestamp.isEmpty()) {
                // Socket events and legacy queue rows use a few compatible
                // timestamp shapes. Preserve their original operational day.
                Date d = null;
                for (String format : new String[]{
                        "yyyy-MM-dd'T'HH:mm:ss.SSS",
                        "yyyy-MM-dd'T'HH:mm:ss",
                        "yyyy-MM-dd HH:mm:ss"
                }) {
                    try {
                        d = new java.text.SimpleDateFormat(format, Locale.US).parse(timestamp);
                        if (d != null) break;
                    } catch (Exception ignored) {
                    }
                }
                opDate = getOperationalDate(d != null ? d.getTime() : System.currentTimeMillis());
            } else {
                opDate = getOperationalDate(System.currentTimeMillis());
            }
        } catch (Exception e) {
            opDate = getOperationalDate(System.currentTimeMillis());
        }

        ContentValues cv = new ContentValues();
        cv.put("id_key", key);
        cv.put("person_id", personId);
        cv.put("local_uid", localUid);
        cv.put("name", name);
        cv.put("last_status", normalizeAttendanceStatus(status));
        cv.put("last_timestamp", timestamp);
        cv.put("operational_date", opDate);
        db.insertWithOnConflict("attendance_state", null, cv, SQLiteDatabase.CONFLICT_REPLACE);
    }

    /**
     * Returns [last_status, operational_date] for the person, or null if not found.
     * Uses three-tier lookup: pid: key first, then lu: key, then name fallback.
     */
    public String[] getAttendanceStateRow(String personId, String localUid, String name) {
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor c = null;
        try {
            // Tier 1: try pid: key
            if (personId != null && !personId.isEmpty()) {
                c = db.rawQuery("SELECT last_status, operational_date FROM attendance_state WHERE id_key = ? LIMIT 1",
                        new String[]{"pid:" + personId});
                if (c.moveToFirst()) {
                    String st = normalizeAttendanceStatus(c.getString(0));
                    String od = c.getString(1);
                    c.close();
                    return new String[]{st, od};
                }
                c.close(); c = null;
            }
            // Tier 2: try lu: key
            if (localUid != null && !localUid.isEmpty()) {
                c = db.rawQuery("SELECT last_status, operational_date FROM attendance_state WHERE id_key = ? LIMIT 1",
                        new String[]{"lu:" + localUid});
                if (c.moveToFirst()) {
                    String st = normalizeAttendanceStatus(c.getString(0));
                    String od = c.getString(1);
                    c.close();
                    return new String[]{st, od};
                }
                c.close(); c = null;
            }
            // Tier 3: name fallback (last resort)
            if (name != null && !name.isEmpty()) {
                c = db.rawQuery("SELECT last_status, operational_date FROM attendance_state WHERE name = ? ORDER BY last_timestamp DESC LIMIT 1",
                        new String[]{name});
                if (c.moveToFirst()) {
                    String st = normalizeAttendanceStatus(c.getString(0));
                    String od = c.getString(1);
                    c.close();
                    return new String[]{st, od};
                }
            }
        } catch (Exception ignored) {
        } finally {
            if (c != null) { try { c.close(); } catch (Exception ignored) {} }
        }
        return null;
    }

    public String getAttendanceStateStatus(String personId, String localUid, String name) {
        String[] row = getAttendanceStateRow(personId, localUid, name);
        return row != null ? row[0] : null;
    }

    /**
     * Resolves the existing id_key in attendance_state for a person.
     * Used during upsert to find an existing lu: record and return its key
     * even when we now have a pid:. Avoids creating duplicate rows.
     */
    private String resolveAttendanceStateKey(SQLiteDatabase db, String personId, String localUid) {
        // If we have a personId, the canonical key is pid:
        if (personId != null && !personId.isEmpty()) {
            return "pid:" + personId;
        }
        // Otherwise, check if a lu: record already exists
        if (localUid != null && !localUid.isEmpty()) {
            return "lu:" + localUid;
        }
        return null;
    }

    private String makeAttendanceStateKey(String personId, String localUid, String name) {
        if (personId != null && !personId.isEmpty()) return "pid:" + personId;
        if (localUid != null && !localUid.isEmpty()) return "lu:" + localUid;
        return null;
    }

    /**
     * Computes the operational date for a given epoch timestamp in milliseconds.
     *
     * <p>The operational day runs from 06:00 AM to 05:59:59 AM the following calendar day.
     * Any time before 06:00 AM is considered part of the previous day's operational shift.
     *
     * <p>Formula: operational_date = calendar_date(epoch_ms − 6_hours)
     *
     * @param epochMs epoch milliseconds (e.g., System.currentTimeMillis())
     * @return date string in "yyyy-MM-dd" format representing the operational day
     */
    public static String getOperationalDate(long epochMs) {
        // Subtract 6 hours from the epoch, then format as a calendar date
        long adjusted = epochMs - (6L * 60L * 60L * 1000L);
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        return sdf.format(new Date(adjusted));
    }

    private String normalizeAttendanceStatus(String status) {
        if (status == null) return null;
        String cleaned = status.trim();
        if (cleaned.isEmpty()) return null;
        if ("pending".equalsIgnoreCase(cleaned)) return "CHECK_IN";
        return cleaned.toUpperCase();
    }

    public ArrayList<QueueItem> getAttendanceQueue() {
        ArrayList<QueueItem> list = new ArrayList<>();
        SQLiteDatabase db = this.getReadableDatabase();
        try {
            Cursor res = db.rawQuery(
                    "select * from attendance_queue where ifnull(sync_state, 'pending') in ('pending', 'retry') order by timestamp asc, id asc",
                    null);
            res.moveToFirst();

            while (!res.isAfterLast()) {
                QueueItem item = new QueueItem();
                item.id = res.getInt(res.getColumnIndexOrThrow("id"));
                
                int pIdIdx = res.getColumnIndex("person_id");
                if (pIdIdx != -1) item.personId = res.getString(pIdIdx);

                int luIdx = res.getColumnIndex("local_uid");
                if (luIdx != -1) item.localUid = res.getString(luIdx);
                
                item.name = res.getString(res.getColumnIndexOrThrow("name"));
                item.timestamp = res.getString(res.getColumnIndexOrThrow("timestamp"));
                item.status = res.getString(res.getColumnIndexOrThrow("status"));
                item.isLate = res.getInt(res.getColumnIndexOrThrow("is_late")) == 1;
                int explicitIdx = res.getColumnIndex("explicit_status");
                if (explicitIdx != -1) item.explicitStatus = res.getInt(explicitIdx) == 1;
                int previousStatusIdx = res.getColumnIndex("previous_status");
                if (previousStatusIdx != -1) item.previousStatus = res.getString(previousStatusIdx);
                int previousTimestampIdx = res.getColumnIndex("previous_timestamp");
                if (previousTimestampIdx != -1) item.previousTimestamp = res.getString(previousTimestampIdx);
                int attemptsIdx = res.getColumnIndex("attempts");
                if (attemptsIdx != -1) item.attempts = res.getInt(attemptsIdx);
                int sourceTimezoneIdx = res.getColumnIndex("source_timezone");
                if (sourceTimezoneIdx != -1) item.sourceTimezone = res.getString(sourceTimezoneIdx);
                
                byte[] img = SecureBlobCipher.decrypt(res.getBlob(res.getColumnIndexOrThrow("image")));
                if (img != null) {
                    item.image = android.util.Base64.encodeToString(img, android.util.Base64.NO_WRAP);
                }
                
                list.add(item);
                res.moveToNext();
            }
            res.close();
        } catch (Exception e) {
            e.printStackTrace();
        }
        return list;
    }

    public void deleteQueueItem(int id) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.delete("attendance_queue", "id = ?", new String[]{String.valueOf(id)});
    }

    public boolean markQueueItemRetry(int id, String error) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.execSQL(
                "UPDATE attendance_queue SET attempts = ifnull(attempts, 0) + 1, last_error = ?, " +
                        "sync_state = CASE WHEN ifnull(attempts, 0) + 1 >= 10 THEN 'failed' ELSE 'retry' END WHERE id = ?",
                new Object[]{error, id});
        Cursor c = null;
        try {
            c = db.rawQuery("SELECT sync_state FROM attendance_queue WHERE id = ?", new String[]{String.valueOf(id)});
            return c.moveToFirst() && !"failed".equalsIgnoreCase(c.getString(0));
        } finally {
            if (c != null) c.close();
        }
    }

    public void markQueueItemFailed(int id, String error) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv = new ContentValues();
        cv.put("sync_state", "failed");
        cv.put("last_error", error);
        db.update("attendance_queue", cv, "id = ?", new String[]{String.valueOf(id)});
    }

    /** Restore the previous local toggle only when the rejected event is still the newest state. */
    public void restoreAttendanceState(String personId, String localUid, String name,
                                       String rejectedTimestamp, String previousStatus,
                                       String previousTimestamp) {
        SQLiteDatabase db = this.getWritableDatabase();
        String key = makeAttendanceStateKey(personId, localUid, name);
        if (key == null) return;
        Cursor c = null;
        try {
            c = db.rawQuery("SELECT last_timestamp FROM attendance_state WHERE id_key = ? LIMIT 1", new String[]{key});
            if (!c.moveToFirst() || !java.util.Objects.equals(rejectedTimestamp, c.getString(0))) return;
        } finally {
            if (c != null) c.close();
        }
        if (previousStatus == null || previousTimestamp == null) {
            db.delete("attendance_state", "id_key = ?", new String[]{key});
        } else {
            upsertAttendanceState(personId, localUid, name, previousStatus, previousTimestamp);
        }
    }

    public static class QueueItem {
        public int id;
        public String personId;
        public String localUid;
        public String name;
        public String timestamp;
        public String status;
        public boolean isLate;
        public boolean explicitStatus;
        public String previousStatus;
        public String previousTimestamp;
        public int attempts;
        public String sourceTimezone;
        public String image; // Base64
    }

    public String resolvePersonId(String localUid, String name) {
        String id = resolvePersonId(localUid);
        if (id != null && !id.isEmpty() && !id.startsWith("local:")) return id;
        if (name != null && !name.isEmpty()) {
            try {
                SQLiteDatabase db = this.getReadableDatabase();
                Cursor c = db.rawQuery("select id from person where name = ? and id is not null and id != '' and id not like 'local:%' limit 1", new String[]{name});
                try {
                    if (c.moveToFirst()) {
                        String resolved = c.getString(0);
                        if (resolved != null && !resolved.isEmpty() && !resolved.startsWith("local:")) return resolved;
                    }
                } finally {
                    c.close();
                }
            } catch (Exception ignored) {}
        }
        return null;
    }

    public String resolvePersonId(String localUid) {
        try {
            SQLiteDatabase db = this.getReadableDatabase();
            if (localUid != null && !localUid.isEmpty()) {
                Cursor c = db.rawQuery("select id from person where local_uid = ? and id is not null and id != '' and id not like 'local:%' limit 1", new String[]{localUid});
                try {
                    if (c.moveToFirst()) {
                        String id = c.getString(0);
                        if (id != null && !id.isEmpty() && !id.startsWith("local:")) return id;
                    }
                } finally {
                    c.close();
                }
            }
        } catch (Exception ignored) {}
        return null;
    }

    public ArrayList<Person> getUnsyncedPersons() {
        ArrayList<Person> list = new ArrayList<>();
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor res = null;
        try {
            res = db.rawQuery("select local_uid, id, name, face, templates, phone, department, designation, shift, custom_data, synced, display_id from person where synced = 0", null);
            if (res.moveToFirst()) {
                while (!res.isAfterLast()) {
                    String localUid = res.getString(res.getColumnIndexOrThrow("local_uid"));
                    String id = "";
                    int idIdx = res.getColumnIndex("id");
                    if (idIdx != -1) id = res.getString(idIdx);
                    String name = res.getString(res.getColumnIndexOrThrow("name"));
                    byte[] faceJpg = SecureBlobCipher.decrypt(res.getBlob(res.getColumnIndexOrThrow("face")));
                    byte[] templates = SecureBlobCipher.decrypt(res.getBlob(res.getColumnIndexOrThrow("templates")));
                    String phone = "";
                    String department = "";
                    String designation = "";
                    String shift = "";
                    String customData = "";
                    int phoneIdx = res.getColumnIndex("phone");
                    if (phoneIdx != -1) phone = res.getString(phoneIdx);
                    int deptIdx = res.getColumnIndex("department");
                    if (deptIdx != -1) department = res.getString(deptIdx);
                    int desigIdx = res.getColumnIndex("designation");
                    if (desigIdx != -1) designation = res.getString(desigIdx);
                    int shiftIdx = res.getColumnIndex("shift");
                    if (shiftIdx != -1) shift = res.getString(shiftIdx);
                    int cdIdx = res.getColumnIndex("custom_data");
                    if (cdIdx != -1) customData = res.getString(cdIdx);
                    int displayId = 0;
                    int dispIdx = res.getColumnIndex("display_id");
                    if (dispIdx != -1) displayId = res.getInt(dispIdx);

                    if (templates != null) {
                        Bitmap face = (faceJpg != null) ? BitmapFactory.decodeByteArray(faceJpg, 0, faceJpg.length) : null;
                        Person p = new Person(localUid, id, name, templates, phone, department, designation, shift, customData, face);
                        p.synced = false;
                        p.displayId = displayId;
                        list.add(p);
                    }
                    res.moveToNext();
                }
            }
        } catch (Exception ignored) {
        } finally {
            try {
                if (res != null) res.close();
            } catch (Exception ignored) {}
        }
        return list;
    }

    public void insertDeleteQueue(String personId, String localUid, String name, String createdAt) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv = new ContentValues();
        cv.put("person_id", personId);
        cv.put("local_uid", localUid);
        cv.put("name", name);
        cv.put("created_at", createdAt);
        cv.put("sync_state", "pending");
        cv.put("attempts", 0);
        db.insertWithOnConflict("delete_queue", null, cv, SQLiteDatabase.CONFLICT_IGNORE);
    }

    public ArrayList<DeleteQueueItem> getDeleteQueue() {
        ArrayList<DeleteQueueItem> list = new ArrayList<>();
        SQLiteDatabase db = this.getReadableDatabase();
        Cursor res = null;
        try {
            res = db.rawQuery("select * from delete_queue where ifnull(sync_state, 'pending') in ('pending', 'retry') order by created_at asc, id asc", null);
            if (res.moveToFirst()) {
                while (!res.isAfterLast()) {
                    DeleteQueueItem item = new DeleteQueueItem();
                    item.id = res.getInt(res.getColumnIndexOrThrow("id"));
                    int pidIdx = res.getColumnIndex("person_id");
                    if (pidIdx != -1) item.personId = res.getString(pidIdx);
                    int luIdx = res.getColumnIndex("local_uid");
                    if (luIdx != -1) item.localUid = res.getString(luIdx);
                    int nameIdx = res.getColumnIndex("name");
                    if (nameIdx != -1) item.name = res.getString(nameIdx);
                    int caIdx = res.getColumnIndex("created_at");
                    if (caIdx != -1) item.createdAt = res.getString(caIdx);
                    int attemptsIdx = res.getColumnIndex("attempts");
                    if (attemptsIdx != -1) item.attempts = res.getInt(attemptsIdx);
                    list.add(item);
                    res.moveToNext();
                }
            }
        } catch (Exception ignored) {
        } finally {
            try {
                if (res != null) res.close();
            } catch (Exception ignored) {}
        }
        return list;
    }

    public void deleteDeleteQueueItem(int id) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.delete("delete_queue", "id = ?", new String[]{String.valueOf(id)});
    }

    public boolean markDeleteQueueItemRetry(int id, String error) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.execSQL(
                "UPDATE delete_queue SET attempts = ifnull(attempts, 0) + 1, last_error = ?, " +
                        "sync_state = CASE WHEN ifnull(attempts, 0) + 1 >= 10 THEN 'failed' ELSE 'retry' END WHERE id = ?",
                new Object[]{error, id}
        );
        Cursor c = null;
        try {
            c = db.rawQuery("SELECT sync_state FROM delete_queue WHERE id = ?", new String[]{String.valueOf(id)});
            return c.moveToFirst() && "retry".equals(c.getString(0));
        } finally {
            if (c != null) c.close();
        }
    }

    public void markDeleteQueueItemFailed(int id, String error) {
        SQLiteDatabase db = this.getWritableDatabase();
        ContentValues cv = new ContentValues();
        cv.put("sync_state", "failed");
        cv.put("last_error", error);
        db.update("delete_queue", cv, "id = ?", new String[]{String.valueOf(id)});
    }

    public static class DeleteQueueItem {
        public int id;
        public String personId;
        public String localUid;
        public String name;
        public String createdAt;
        public int attempts;
    }

    public void runInTransaction(Runnable action) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.beginTransaction();
        try {
            action.run();
            db.setTransactionSuccessful();
        } finally {
            db.endTransaction();
        }
    }

    // Optimization: Bulk insertion using transactions is 100x faster for large datasets
    public void bulkInsertPersons(java.util.List<Person> persons) {
        SQLiteDatabase db = this.getWritableDatabase();
        db.beginTransaction();
        try {
            for (Person p : persons) {
                // Reuse existing insert logic
                insertPersonInternal(p.localUid, p.id, p.name, null, p.templates, p.phone, p.department, p.designation, p.shift, p.customData, p.synced, p.displayId);
            }
            db.setTransactionSuccessful();
        } catch (Exception e) {
            e.printStackTrace();
        } finally {
            db.endTransaction();
        }
    }
}
