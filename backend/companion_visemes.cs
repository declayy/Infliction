using System;
using System.Collections.Generic;
using System.Speech.Synthesis;

public sealed class CompanionViseme {
    public int id { get; set; }
    public double start { get; set; }
    public double duration { get; set; }
}

public static class CompanionVisemes {
    public static CompanionViseme[] Speak(SpeechSynthesizer speech, string text) {
        var events = new List<CompanionViseme>();
        EventHandler<VisemeReachedEventArgs> handler = (sender, e) => {
            lock (events) {
                events.Add(new CompanionViseme {
                    id = e.Viseme,
                    start = e.AudioPosition.TotalSeconds,
                    duration = e.Duration.TotalSeconds
                });
            }
        };
        speech.VisemeReached += handler;
        try { speech.Speak(text); }
        finally { speech.VisemeReached -= handler; }
        lock (events) { return events.ToArray(); }
    }
}
