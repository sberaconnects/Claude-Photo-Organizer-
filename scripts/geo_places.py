"""Offline geographical lookup using GeoNames populated places."""

import math
import os
import zipfile

from scipy.spatial import cKDTree
from photo_metadata import valid_coordinates


DEFAULT_DATABASE = "/app/work/geonames/cities500.zip"
EARTH_RADIUS_KM = 6371.0088


def sphere_point(latitude, longitude):
    lat = math.radians(latitude)
    lon = math.radians(longitude)

    return (
        math.cos(lat) * math.cos(lon),
        math.cos(lat) * math.sin(lon),
        math.sin(lat),
    )


class GeoPlaces:

    def __init__(self, path=None):
        path = path or os.environ.get(
            "PHOTO_GEONAMES_FILE",
            DEFAULT_DATABASE
        )

        self.places = []
        points = []

        with zipfile.ZipFile(path) as archive:
            with archive.open("cities500.txt") as stream:
                for line in stream:
                    fields = line.decode("utf-8").rstrip("\n").split("\t")

                    if len(fields) < 19:
                        continue

                    coordinates = valid_coordinates(
                        fields[4], fields[5]
                    )

                    if not coordinates or not fields[1] or not fields[8]:
                        continue

                    if fields[6] != "P":
                        continue

                    self.places.append({
                        "id": fields[0],
                        "city": fields[1],
                        "country": fields[8],
                    })

                    points.append(sphere_point(*coordinates))

        if not points:
            raise ValueError("No valid geographical places found")

        self.tree = cKDTree(points)

    def lookup(self, coordinates, max_km=25.0):
        if not isinstance(coordinates, (list, tuple)):
            return None

        if len(coordinates) != 2:
            return None

        coordinates = valid_coordinates(*coordinates)

        if coordinates is None:
            return None

        chord, index = self.tree.query(
            sphere_point(*coordinates)
        )

        distance = (
            2 * EARTH_RADIUS_KM *
            math.asin(min(1.0, float(chord) / 2))
        )

        if distance > max_km:
            return None

        return {
            **self.places[int(index)],
            "distance_km": round(distance, 2),
            "approximate": True,
        }
