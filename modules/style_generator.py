"""
ArchX3D — legacy text styling
=============================
Asks Gemini for wall colours and floor materials from the plan's geometry.

This sends part of the drawing to Google, so it runs only when the user asked
for it by name (``main.py --ai-styling``), never as a fallback, and never while
ARCHX3D_OFFLINE is set. What is sent is `drawing_summary` and nothing else.
"""

import os
import json
import sys


def drawing_summary(geometry):
    """The part of ``geometry.json`` that is sent: coordinates, sizes and types.

    Named field by field, because the document also holds the drawing's path on
    this computer, its layer names, the text written on it and the evidence for
    every decision, and more may be added to it.
    """
    def pick(items, *names):
        return [{name: item[name] for name in names if name in item}
                for item in items or []]

    return {
        "units": "meters",
        "walls": pick(geometry.get("walls"), "start", "end", "thickness"),
        "rooms": pick(geometry.get("rooms"), "room_type", "area", "polygon"),
        "openings": pick(geometry.get("openings"), "kind", "position", "width"),
    }


def generate_styling(geometry_path, output_path):
    """
    Generates interior design styling using Gemini API based on geometry data.
    """
    if os.environ.get("ARCHX3D_OFFLINE", "") not in ("", "0"):
        print("Error: offline mode is on (ARCHX3D_OFFLINE), so nothing is sent to Gemini.")
        sys.exit(1)

    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        print("Error: GEMINI_API_KEY environment variable not found.")
        sys.exit(1)

    try:
        with open(geometry_path, 'r') as f:
            geometry_data = json.load(f)
    except FileNotFoundError:
        print(f"Error: Geometry file not found at {geometry_path}")
        sys.exit(1)
    except json.JSONDecodeError:
        print(f"Error: Invalid JSON in {geometry_path}")
        sys.exit(1)

    import google.generativeai as genai

    genai.configure(api_key=api_key)

    prompt = f"""
    You are an expert interior designer. Analyze the following 2D floor plan geometry data (walls defined by start/end coordinates in meters) and generate a cohesive interior design style.

    Geometry Data:
    {json.dumps(drawing_summary(geometry_data))}

    Based on the dimensions and layout, infer probable room types (e.g., Living Room, Bedroom, Kitchen). 
    The layout seems to be a 10x6m area divided into two 5x6m rooms by a wall at x=5.

    Output a STRICT JSON object (no markdown formatting, no code blocks) with the following schema:
    {{
      "rooms": [
        {{
          "room_type": "guessed_type",
          "description": "brief rationale",
          "wall_color_hex": "#RRGGBB",
          "floor_material": "material_name",
          "furniture_assets": [
            "low_poly_asset_1",
            "low_poly_asset_2",
            "low_poly_asset_3"
          ]
        }}
      ],
      "overall_style": "style_name (e.g., Modern, Scandinavian)"
    }}

    Ensure there are 3-5 low-poly furniture assets per room.
    """

    model = genai.GenerativeModel("gemini-flash-latest")
    
    print("Querying Gemini API for styling...")
    try:
        response = model.generate_content(
            prompt,
            generation_config={"response_mime_type": "application/json"}
        )
        
        styling_data = json.loads(response.text)
        
        with open(output_path, 'w') as f:
            json.dump(styling_data, f, indent=4)
            
        print(f"Styling data saved to {output_path}")
        
    except Exception as e:
        print(f"Error calling Gemini API or saving output: {e}")
        sys.exit(1)

if __name__ == "__main__":
    arguments = [a for a in sys.argv[1:] if a != "--use-ai"]
    if len(arguments) != 2 or "--use-ai" not in sys.argv:
        print("Usage: python style_generator.py <geometry_json> <output_json> --use-ai")
        print("--use-ai agrees to send the plan's coordinates to Google Gemini. "
              "Nothing was sent.")
        sys.exit(2)
    generate_styling(*arguments)
