# Video script: Site-Weather Watch (about 5 minutes)

Record the screen with the dashboard open at the public link. Speak naturally; the times are a guide.

---

## 0:00 to 0:40: Who it is for and the problem
**Show:** the top of the dashboard (title and intro text).

> "Hi, I'm Samuel Molina. This is Site-Weather Watch, a live dashboard for construction superintendents
> and project managers in Metro Vancouver, the Fraser Valley and Victoria.
> Every day they decide: can we pour concrete, run the crane, do roofing or painting, should we call crews in?
> Those decisions depend on free weather forecasts, but those forecasts come from global models with local errors.
> A forecast that is 2 degrees too warm can mean a concrete pour that cures badly.
> So this dashboard learns each site's forecast error and corrects it as new data arrives."

## 0:40 to 1:20: Data sources and database
**Show:** tab 5 "Data & pipeline": the sources text, the "Database contents" table, the collector log.

> "It combines four free sources into one SQLite database: the Open-Meteo forecast and its historical archive,
> and real observations from four airport weather stations, from NOAA's live METAR feed and the Iowa Mesonet archive.
> A background collector downloads new data every 10 minutes. Here you can see the rows per source and the latest
> collector runs. Every prediction the model makes is stored too, and is filled in with the actual value when the
> observation arrives."

## 1:20 to 2:20: Site planner (problem and solutions for the audience)
**Show:** tab 1 "Site planner". Station = Vancouver Intl. Point at the cards, the chart, the go/no-go table, the recommendations.
Then switch the station to "All stations".

> "This is what a superintendent sees first. Current conditions at the station, and the corrected outlook for the
> next 12 hours: temperature, chance of rain and wind. Each activity has a rule: concrete needs at least 5 degrees
> and less than 40 percent chance of rain; the crane needs wind under 40 km/h.
> The table shows go or no-go for every hour, and the recommendations give the best work window,
> or, if there isn't one, why, and what to do: re-schedule, or prepare tarps and heating blankets.
> It also says what the model learned: here the raw forecast was running too cold.
> With 'All stations' I can compare sites and send crews to the one with the best window."

## 2:20 to 3:50: Prediction correction (the key part)
**Show:** tab 2 "Forecast vs actual" (variable Temperature, horizon 3 h, range Last 7 days); point at the green "live" band.
Then tab 3 "Self-correction" with range **Last 14 days**.

> "Here is the forecast versus what actually happened: black is the observation, orange dotted is the raw forecast,
> blue is my corrected forecast. The green band is the live period, collected since the dashboard went online.
>
> How does it correct itself? Every hour, when a new observation arrives, the engine compares it with every prediction
> that targeted that hour, then updates the model. For temperature and wind I use recursive least squares, which
> learns the forecast's error from the time of day, the error right now and the forecast value. For rain I use an online
> logistic calibration. The model starts with no correction, so everything you see was learned from the data.
>
> This chart is the rolling 24-hour error: lower is better. The blue corrected line sits under the raw line most of the time.
> Over two weeks temperature error dropped 16 percent and wind error 21 percent.
> This bar chart shows the gain is largest for the next hours: 33 percent at one hour ahead.
> And here are the model weights changing after each update: you can see the model adapting itself."

## 3:50 to 4:30: Decision impact
**Show:** tab 4 "Decision impact", activity Concrete pour, range Last 14 days; then switch the activity to show it is interactive.

> "Does that matter for decisions? For concrete pours, the corrected forecast made about 300 fewer wrong go/no-go calls
> than the raw forecast: fewer crews sent out into bad weather, and fewer good working hours lost."

## 4:30 to 5:00: Wrap up
**Show:** tab 1 again.

> "To summarize: four data sources in one database, a near real-time dashboard that refreshes automatically,
> a model that corrects itself every hour, and clear recommendations for construction teams.
> The limitations: rain is hard to predict at a single station, and airports stand in for job sites.
> Thanks for watching."

---

### Before recording
- Make sure the "dashboard public" and "public link" terminal tabs are running and the link opens.
- Use range "Last 14 days" in tab 3 to show learning from a cold start.
- Numbers may change slightly as live data arrives; read them off the screen.
