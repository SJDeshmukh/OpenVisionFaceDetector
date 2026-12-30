package com.faceplugin.facerecognition;

import org.junit.Test;
import java.util.Calendar;
import java.util.TimeZone;
import static org.junit.Assert.*;

public class HostelEveningWindowTest {
    private long utc(int hour, int minute) {
        Calendar value = Calendar.getInstance(TimeZone.getTimeZone("UTC"));
        value.clear();
        value.set(2026, Calendar.DECEMBER, 30, hour, minute);
        return value.getTimeInMillis();
    }

    @Test public void startIsInclusiveAndEndIsExclusive() {
        assertFalse(HostelEveningWindow.contains(utc(13, 29), "19:00", "21:00", "Asia/Kolkata"));
        assertTrue(HostelEveningWindow.contains(utc(13, 30), "19:00", "21:00", "Asia/Kolkata"));
        assertFalse(HostelEveningWindow.contains(utc(15, 30), "19:00", "21:00", "Asia/Kolkata"));
    }

    @Test public void overnightAndInvalidSchedulesFailSafely() {
        assertTrue(HostelEveningWindow.contains(utc(19, 0), "22:00", "02:00", "Asia/Kolkata"));
        assertFalse(HostelEveningWindow.contains(utc(19, 0), "22:00", "02:00", "No/SuchZone"));
        assertFalse(HostelEveningWindow.contains(utc(19, 0), "22:00", "22:00", "Asia/Kolkata"));
    }
}
