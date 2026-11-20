format_duration drops the seconds when there are also minutes or hours

`format_duration(90)` returns `"1m"`. I expected `"1m30s"`.

Same thing with `format_duration(3725)`: it gives `"1h2m"`, but 3725 seconds is one hour, two minutes and five seconds, so it should be `"1h2m5s"`.

Whole minutes and hours look right, and so do values under a minute.
