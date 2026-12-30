package com.faceplugin.facerecognition;

import java.util.Calendar;
import java.util.TimeZone;

/** Pure window calculation; use the trusted server-clock anchor, not wall clock. */
public final class HostelEveningWindow {
    private HostelEveningWindow() {}

    public static boolean contains(long utcMillis, String start, String end, String timezoneId) {
        int from = parseMinutes(start);
        int to = parseMinutes(end);
        if (from < 0 || to < 0 || from == to || timezoneId == null || timezoneId.isEmpty()) return false;
        TimeZone zone = TimeZone.getTimeZone(timezoneId);
        // getTimeZone silently substitutes GMT for an unknown identifier.
        if ("GMT".equals(zone.getID()) && !"GMT".equals(timezoneId)) return false;
        Calendar calendar = Calendar.getInstance(zone);
        calendar.setTimeInMillis(utcMillis);
        int current = calendar.get(Calendar.HOUR_OF_DAY) * 60 + calendar.get(Calendar.MINUTE);
        return from < to ? current >= from && current < to : current >= from || current < to;
    }

    private static int parseMinutes(String value) {
        if (value == null || !value.matches("[0-9]{2}:[0-9]{2}")) return -1;
        int hours = Integer.parseInt(value.substring(0, 2));
        int minutes = Integer.parseInt(value.substring(3));
        return hours < 24 && minutes < 60 ? hours * 60 + minutes : -1;
    }
}
