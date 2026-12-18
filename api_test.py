import requests

query = """query { station(id: "10546") { name airPollutionReading { aqi coords { lat lon } } } }"""
response = requests.post("https://app.birdweather.com/graphql", json={"query": query})
print(response.text)