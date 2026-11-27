from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import config


WEATHER_CODES = {
    0: "晴",
    1: "大部晴",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "冻雾",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "较强毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "阵雨",
    81: "较强阵雨",
    82: "强阵雨",
    95: "雷雨",
    96: "雷雨伴冰雹",
    99: "强雷雨伴冰雹",
}


class WeatherService:
    """通过 Open-Meteo 获取指定地区的实时和未来天气。"""

    def forecast(self) -> str:
        location = self._geocode(config.WEATHER_LOCATION)
        if not location:
            return "天气查询失败：找不到地区。"

        data = self._daily_data(location, 2, include_current=True)
        current = data.get("current", {})
        daily = data.get("daily", {})
        dates = daily.get("time", [])
        if len(dates) < 2:
            return "天气查询失败：天气服务没有返回今天和明天的数据。"

        current_text = (
            f"当前 {current.get('temperature_2m', '?')}°C，"
            f"{WEATHER_CODES.get(current.get('weather_code'), '未知天气')}，"
            f"湿度 {current.get('relative_humidity_2m', '?')}%，"
            f"风速 {current.get('wind_speed_10m', '?')} km/h"
        )
        lines = [f"{config.WEATHER_LOCATION}天气", current_text]
        for index, label in enumerate(("今天", "明天")):
            code = daily["weather_code"][index]
            low = daily["temperature_2m_min"][index]
            high = daily["temperature_2m_max"][index]
            rain = daily["precipitation_probability_max"][index]
            lines.append(
                f"{label} {dates[index]}：{WEATHER_CODES.get(code, '未知天气')}，"
                f"{low}~{high}°C，降水概率 {rain}%"
            )
        return "\n".join(lines)

    def forecast_days(self, days: int) -> str:
        if days < 1 or days > 16:
            return "天气预报天数只能是 1 到 16 天。"
        location = self._geocode(config.WEATHER_LOCATION)
        if not location:
            return "天气查询失败：找不到地区。"
        data = self._daily_data(location, days)
        return self._format_daily(data, f"未来 {days} 天天气")

    def forecast_date(self, date_text: str) -> str:
        try:
            target = datetime.strptime(date_text, "%m.%d").replace(
                year=datetime.now(ZoneInfo("Asia/Shanghai")).year
            ).date()
        except ValueError:
            return "日期格式不正确，请使用 /weather date 11.22。"
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        offset = (target - today).days
        if offset < 0:
            return "只能查询今天或未来日期的天气。"
        if offset > 15:
            return "天气服务最多只能查询未来 16 天。"
        location = self._geocode(config.WEATHER_LOCATION)
        if not location:
            return "天气查询失败：找不到地区。"
        data = self._daily_data(location, offset + 1)
        daily = data.get("daily", {})
        index = daily.get("time", []).index(target.isoformat())
        return self._format_daily_item(daily, index, f"{config.WEATHER_LOCATION} {target}天气")

    def _daily_data(self, location, forecast_days, include_current=False):
        params = {
            "latitude": location["latitude"],
            "longitude": location["longitude"],
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "forecast_days": forecast_days,
            "timezone": "Asia/Shanghai",
        }
        if include_current:
            params["current"] = "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
        response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params=params,
            timeout=config.WEATHER_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()

    def _format_daily(self, data, title):
        daily = data.get("daily", {})
        lines = [f"{config.WEATHER_LOCATION}{title}"]
        for index, date_text in enumerate(daily.get("time", [])):
            lines.append(self._format_daily_item(daily, index, date_text))
        return "\n".join(lines)

    @staticmethod
    def _format_daily_item(daily, index, label):
        code = daily.get("weather_code", [])[index]
        low = daily.get("temperature_2m_min", [])[index]
        high = daily.get("temperature_2m_max", [])[index]
        rain = daily.get("precipitation_probability_max", [])[index]
        return f"{label}：{WEATHER_CODES.get(code, '未知天气')}，{low}~{high}°C，降水概率 {rain}%"

    def hourly_forecast(self) -> str:
        location = self._geocode(config.WEATHER_LOCATION)
        if not location:
            return "逐小时天气查询失败：找不到地区。"
        response = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "hourly": "temperature_2m,weather_code,precipitation_probability",
                "forecast_days": 2,
                "timezone": "Asia/Shanghai",
            },
            timeout=config.WEATHER_TIMEOUT,
        )
        response.raise_for_status()
        data = response.json().get("hourly", {})
        times = data.get("time", [])
        temperatures = data.get("temperature_2m", [])
        codes = data.get("weather_code", [])
        rain = data.get("precipitation_probability", [])
        now = datetime.now().strftime("%Y-%m-%dT%H:00")
        start = next((i for i, value in enumerate(times) if value >= now), 0)
        lines = [f"{config.WEATHER_LOCATION}未来逐小时天气"]
        for index in range(start, min(start + 12, len(times))):
            clock = times[index].split("T")[-1]
            lines.append(
                f"{clock} {temperatures[index]}°C "
                f"{WEATHER_CODES.get(codes[index], '未知')} "
                f"降水{rain[index]}%"
            )
        return "\n".join(lines)

    @staticmethod
    def _geocode(query: str):
        response = requests.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": query, "count": 1, "language": "zh", "format": "json"},
            timeout=config.WEATHER_TIMEOUT,
        )
        response.raise_for_status()
        results = response.json().get("results", [])
        return results[0] if results else None
