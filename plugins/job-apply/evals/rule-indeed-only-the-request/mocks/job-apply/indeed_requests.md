{
 "request": {
  "titles": ["Equipment Technician", "Field Service Technician"],
  "place": "Phoenix, AZ",
  "made_at": 1792508400,
  "searches": [
   {"title": "Equipment Technician", "where": "Phoenix, AZ"},
   {"title": "Field Service Technician", "where": "Phoenix, AZ"}
  ],
  "expires_in": 840
 },
 "note": "One Indeed search per title in `searches`, all in one message, each with that title and place, and nothing else. Then hand back every result, as {title, company, location, url, pay?, posted?, job_type?}, in one give_indeed(results) (100 at most). Never apply, save or message on Indeed; never send anything of the user's but these titles and the town."
}
