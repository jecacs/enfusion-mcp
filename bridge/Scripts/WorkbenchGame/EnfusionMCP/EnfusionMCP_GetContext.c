/**
 * SPDX-License-Identifier: MIT
 * Adapted JsonApiStruct/NetApiHandler patterns from the MIT-licensed upstream:
 * https://github.com/steffenbk/enfusion-mcp-BK
 * Upstream commit: 0acfa884228477043c6b4c2b8c7f0c270d648398
 * See the source repository NOTICE.md for complete attribution.
 *
 * Staged read-only bridge endpoint. UNVERIFIED_LIVE until ValidateScripts.
 * APIFunc: EnfusionMCP_GetContext
 */

class EnfusionMCP_ContextVec3 : JsonApiStruct
{
	float x;
	float y;
	float z;

	void EnfusionMCP_ContextVec3()
	{
		// A missing component must not decode to a valid zero coordinate.
		x = 1000001.0;
		y = 1000001.0;
		z = 1000001.0;
		RegV("x");
		RegV("y");
		RegV("z");
	}
}

class EnfusionMCP_EditorSnapshot
{
	static const string BRIDGE_PROTOCOL_VERSION = "enfusion-mcp-bridge-v2";
	static const string BRIDGE_BUILD_ID = "enfusion-mcp-bridge-v2-read-only";
	static const int MAX_WORLD_PATH_LENGTH = 512;
	static const int MAX_WORLD_ABSOLUTE_PATH_LENGTH = 4096;
	static const int MAX_CONTEXT_POINTS = 1024;
	static const int MAX_POLYGON_POINTS = 1000;

	string worldPath;
	string worldAbsolutePath;
	int subscene;

	bool ReadWorld(WorldEditorAPI api)
	{
		worldPath = "";
		worldAbsolutePath = "";
		subscene = api.GetCurrentSubScene();
		api.GetWorldPath(worldPath);
		if (worldPath.Length() > MAX_WORLD_PATH_LENGTH)
		{
			worldPath = "";
			return false;
		}
		// Do not look up an unqualified resource through the current project search path.
		if (!worldPath.StartsWith("$") && !worldPath.StartsWith("{"))
			return false;

		string absolutePath;
		if (!Workbench.GetAbsolutePath(worldPath, absolutePath, true))
			return false;
		absolutePath.Replace("/", "\\");
		if (absolutePath.Length() < 4 || absolutePath.Length() > MAX_WORLD_ABSOLUTE_PATH_LENGTH
			|| absolutePath.Substring(1, 2) != ":\\")
			return false;
		string drive = absolutePath.Substring(0, 1);
		drive.ToUpper();
		int driveCode = drive.ToAscii(0);
		if (driveCode < 65 || driveCode > 90)
			return false;
		string tail = absolutePath.Substring(3, absolutePath.Length() - 3);
		array<string> components = {};
		tail.Split("\\", components, false);
		foreach (string component : components)
		{
			if (component == "" || component == "." || component == ".." || component.Contains(":"))
				return false;
		}
		worldAbsolutePath = drive + ":\\" + tail;
		return true;
	}

	static string CheckEditState(WorldEditorAPI api)
	{
		if (api.IsGameMode())
			return "EDIT_MODE_REQUIRED";
		if (api.IsPrefabEditMode())
			return "PREFAB_MODE_FORBIDDEN";
		if (api.IsDoingEditAction() || api.UndoOrRedoIsRestoring())
			return "EDITOR_BUSY";
		if (!api.GetWorld())
			return "WORLD_UNAVAILABLE";
		return "";
	}

	string CheckTarget(
		WorldEditorAPI api,
		string expectedWorld,
		string expectedAbsolutePath,
		int expectedSubscene,
		string targetLayer,
		int targetLayerId
	)
	{
		string code = CheckEditState(api);
		if (code != "")
			return code;
		if (!ReadWorld(api) || expectedAbsolutePath == "")
			return "PROJECT_UNVERIFIED";
		if (worldPath != expectedWorld || subscene < 0 || subscene != expectedSubscene)
			return "STALE_WORLD";
		if (worldAbsolutePath != expectedAbsolutePath)
			return "STALE_PROJECT";
		int observedLayerId = api.GetSubsceneLayerId(subscene, targetLayer);
		if (observedLayerId < 0 || api.GetSubsceneLayerPath(subscene, observedLayerId) != targetLayer)
			return "LAYER_NOT_FOUND";
		if (observedLayerId != targetLayerId)
			return "STALE_LAYER";
		return "";
	}

	string CheckActiveSelection(
		WorldEditorAPI api,
		int targetLayerId,
		string selectedName,
		string selectedClass,
		array<ref EnfusionMCP_ContextVec3> expectedPoints
	)
	{
		if (api.GetCurrentEntityLayerId() != targetLayerId)
			return "STALE_LAYER";
		if (api.IsEntityLayerLockedHierarchy(subscene, targetLayerId))
			return "LAYER_LOCKED";
		if (selectedName == "" || selectedClass == "" || api.GetSelectedEntitiesCount() != 1)
			return "STALE_SHAPE";
		IEntitySource selectedSource = api.GetSelectedEntity(0);
		if (!selectedSource || selectedSource.GetName() != selectedName
			|| selectedSource.GetClassName() != selectedClass)
			return "STALE_SHAPE";
		PolylineShapeEntity polygon = PolylineShapeEntity.Cast(api.SourceToEntity(selectedSource));
		if (!polygon || !polygon.IsClosed())
			return "STALE_SHAPE";
		array<vector> observedPoints = {};
		if (ReadShapeWorldPoints(polygon, observedPoints) != "" || !RingMatches(observedPoints, expectedPoints))
			return "STALE_SHAPE";
		return "";
	}

	static bool IsFiniteCoordinate(float value)
	{
		return value == value && Math.AbsFloat(value) <= 1000000.0;
	}

	static bool IsFiniteVector(vector value)
	{
		return IsFiniteCoordinate(value[0])
			&& IsFiniteCoordinate(value[1])
			&& IsFiniteCoordinate(value[2]);
	}

	static bool BoundsAreFiniteAndOrdered(vector boundsMin, vector boundsMax)
	{
		return IsFiniteVector(boundsMin)
			&& IsFiniteVector(boundsMax)
			&& boundsMin[0] <= boundsMax[0]
			&& boundsMin[1] <= boundsMax[1]
			&& boundsMin[2] <= boundsMax[2];
	}

	static string ReadShapeWorldPoints(PolylineShapeEntity polygon, notnull array<vector> points)
	{
		polygon.GetPointsPositions(points);
		if (points.Count() > MAX_CONTEXT_POINTS)
			return "SHAPE_TOO_COMPLEX";
		for (int i = 0; i < points.Count(); i++)
		{
			vector worldPoint = polygon.CoordToParent(points[i]);
			if (!IsFiniteVector(worldPoint))
				return "INVALID_SHAPE_COORDINATE";
			points[i] = worldPoint;
		}
		return "";
	}

	static bool ShapePointMatches(vector observed, EnfusionMCP_ContextVec3 expected)
	{
		return observed[0] == expected.x && observed[1] == expected.y && observed[2] == expected.z;
	}

	static bool RingMatches(array<vector> observed, array<ref EnfusionMCP_ContextVec3> expected)
	{
		int count = observed.Count();
		if (!expected || count < 3 || count > MAX_POLYGON_POINTS || count != expected.Count())
			return false;
		foreach (EnfusionMCP_ContextVec3 point : expected)
		{
			if (!point || !IsFiniteCoordinate(point.x) || !IsFiniteCoordinate(point.y) || !IsFiniteCoordinate(point.z))
				return false;
		}

		// The request carries the actual observed binary32 vertices.
		// Match every vertex in order from any start, in either winding direction.
		for (int start = 0; start < count; start++)
		{
			if (!ShapePointMatches(observed[start], expected[0]))
				continue;
			for (int direction = -1; direction <= 1; direction += 2)
			{
				bool matching = true;
				for (int i = 1; i < count; i++)
				{
					int observedIndex = (start + direction * i + count) % count;
					if (!ShapePointMatches(observed[observedIndex], expected[i]))
					{
						matching = false;
						break;
					}
				}
				if (matching)
					return true;
			}
		}
		return false;
	}

	static string DescribeFailure(string code)
	{
		switch (code)
		{
			case "PROJECT_UNVERIFIED": return "Could not resolve the open world to an existing absolute project path";
			case "STALE_PROJECT": return "The open world resolves to a different project path";
			case "STALE_WORLD": return "The open world or subscene changed";
			case "LAYER_NOT_FOUND": return "Exact target layer path does not exist in the planned subscene";
			case "STALE_LAYER": return "The target layer ID or active layer changed";
			case "LAYER_LOCKED": return "The target layer hierarchy is locked";
			case "STALE_SHAPE": return "The selected closed polyline no longer matches the planned Shape";
			case "EDIT_MODE_REQUIRED": return "WorldEditor must be in normal edit mode";
			case "PREFAB_MODE_FORBIDDEN": return "Prefab edit mode is forbidden";
			case "EDITOR_BUSY": return "An edit action or Undo/Redo is in progress";
			case "WORLD_UNAVAILABLE": return "WorldEditor world is unavailable";
			case "SHAPE_TOO_COMPLEX": return "Selected Shape exceeds 1024 points";
			case "INVALID_SHAPE_COORDINATE": return "Selected Shape has a non-finite or out-of-range point";
		}
		return "The current Workbench target could not be verified";
	}
}

class EnfusionMCP_ContextTerrainBounds : JsonApiStruct
{
	float minX;
	float minY;
	float minZ;
	float maxX;
	float maxY;
	float maxZ;

	void EnfusionMCP_ContextTerrainBounds()
	{
		RegV("minX");
		RegV("minY");
		RegV("minZ");
		RegV("maxX");
		RegV("maxY");
		RegV("maxZ");
	}
}

class EnfusionMCP_GetContextRequest : JsonApiStruct
{
	void EnfusionMCP_GetContextRequest()
	{
		// No request fields. The Python MCP boundary rejects extra arguments.
	}
}

class EnfusionMCP_GetContextResponse : JsonApiStruct
{
	string status;
	string errorCode;
	string message;
	string bridgeProtocolVersion;
	string bridgeBuildId;
	string catalogHash;
	string worldPath;
	string worldAbsolutePath;
	string mode;
	int currentSubscene;
	int currentLayerId;
	string activeLayerPath;
	bool activeLayerLocked;
	bool createEnabled;
	ref EnfusionMCP_ContextTerrainBounds terrainBounds;
	int selectionCount;
	string selectedName;
	string selectedClass;
	bool polygonCompatible;
	bool shapeClosed;
	ref array<ref EnfusionMCP_ContextVec3> m_aShapePointsWorld;

	void EnfusionMCP_GetContextResponse()
	{
		RegV("status");
		RegV("errorCode");
		RegV("message");
		RegV("bridgeProtocolVersion");
		RegV("bridgeBuildId");
		RegV("catalogHash");
		RegV("worldPath");
		RegV("worldAbsolutePath");
		RegV("mode");
		RegV("currentSubscene");
		RegV("currentLayerId");
		RegV("activeLayerPath");
		RegV("activeLayerLocked");
		RegV("createEnabled");
		terrainBounds = new EnfusionMCP_ContextTerrainBounds();
		RegV("terrainBounds");
		RegV("selectionCount");
		RegV("selectedName");
		RegV("selectedClass");
		RegV("polygonCompatible");
		RegV("shapeClosed");
		m_aShapePointsWorld = {};
		currentSubscene = -1;
		currentLayerId = -1;
		mode = "unknown";
		bridgeProtocolVersion = EnfusionMCP_EditorSnapshot.BRIDGE_PROTOCOL_VERSION;
		bridgeBuildId = EnfusionMCP_EditorSnapshot.BRIDGE_BUILD_ID;
		catalogHash = EnfusionMCP_VegetationApply.CATALOG_HASH;
		createEnabled = EnfusionMCP_VegetationApply.MUTATION_IMPLEMENTATION_VALIDATED;
	}

	override void OnPack()
	{
		StartArray("shapePointsWorld");
		for (int i = 0; i < m_aShapePointsWorld.Count(); i++)
			ItemObject(m_aShapePointsWorld[i]);
		EndArray();
	}
}

class EnfusionMCP_GetContext : NetApiHandler
{
	static void Fail(EnfusionMCP_GetContextResponse response, string code, string text)
	{
		response.status = "error";
		response.errorCode = code;
		response.message = text;
	}

	override JsonApiStruct GetRequest()
	{
		return new EnfusionMCP_GetContextRequest();
	}

	override JsonApiStruct GetResponse(JsonApiStruct request)
	{
		EnfusionMCP_GetContextResponse response = new EnfusionMCP_GetContextResponse();
		WorldEditor worldEditor = Workbench.GetModule(WorldEditor);
		if (!worldEditor)
		{
			response.mode = "no_world_editor";
			Fail(response, "WORLD_EDITOR_NOT_RUNNING", "WorldEditor module is not running");
			return response;
		}

		WorldEditorAPI api = worldEditor.GetApi();
		if (!api)
		{
			response.mode = "game";
			Fail(response, "WORLD_EDITOR_API_UNAVAILABLE", "WorldEditorAPI is unavailable");
			return response;
		}

		if (api.IsGameMode())
			response.mode = "game";
		else if (api.IsPrefabEditMode())
			response.mode = "prefab";
		else
			response.mode = "edit";

		EnfusionMCP_EditorSnapshot snapshot = new EnfusionMCP_EditorSnapshot();
		if (!snapshot.ReadWorld(api) || snapshot.subscene < 0)
		{
			Fail(response, "PROJECT_UNVERIFIED", EnfusionMCP_EditorSnapshot.DescribeFailure("PROJECT_UNVERIFIED"));
			return response;
		}
		response.worldPath = snapshot.worldPath;
		response.worldAbsolutePath = snapshot.worldAbsolutePath;
		response.currentSubscene = snapshot.subscene;
		response.currentLayerId = api.GetCurrentEntityLayerId();
		if (response.currentSubscene >= 0 && response.currentLayerId >= 0)
		{
			response.activeLayerPath = api.GetSubsceneLayerPath(response.currentSubscene, response.currentLayerId);
			response.activeLayerLocked = api.IsEntityLayerLockedHierarchy(
				response.currentSubscene,
				response.currentLayerId
			);
		}

		vector boundsMin;
		vector boundsMax;
		if (!worldEditor.GetTerrainBounds(boundsMin, boundsMax))
		{
			Fail(response, "TERRAIN_UNAVAILABLE", "Terrain bounds are unavailable");
			return response;
		}
		if (!EnfusionMCP_EditorSnapshot.BoundsAreFiniteAndOrdered(boundsMin, boundsMax))
		{
			Fail(response, "INVALID_TERRAIN_BOUNDS", "Terrain bounds are non-finite or unordered");
			return response;
		}
		response.terrainBounds.minX = boundsMin[0];
		response.terrainBounds.minY = boundsMin[1];
		response.terrainBounds.minZ = boundsMin[2];
		response.terrainBounds.maxX = boundsMax[0];
		response.terrainBounds.maxY = boundsMax[1];
		response.terrainBounds.maxZ = boundsMax[2];

		response.selectionCount = api.GetSelectedEntitiesCount();
		if (response.selectionCount == 1)
		{
			IEntitySource selectedSource = api.GetSelectedEntity(0);
			if (selectedSource)
			{
				response.selectedName = selectedSource.GetName();
				response.selectedClass = selectedSource.GetClassName();
				IEntity selectedEntity = api.SourceToEntity(selectedSource);
				PolylineShapeEntity polygon = PolylineShapeEntity.Cast(selectedEntity);
				if (polygon)
				{
					response.polygonCompatible = true;
					response.shapeClosed = polygon.IsClosed();
					array<vector> worldPoints = {};
					string code = EnfusionMCP_EditorSnapshot.ReadShapeWorldPoints(polygon, worldPoints);
					if (code != "")
					{
						Fail(response, code, EnfusionMCP_EditorSnapshot.DescribeFailure(code));
						return response;
					}

					foreach (vector worldPoint : worldPoints)
					{
						EnfusionMCP_ContextVec3 point = new EnfusionMCP_ContextVec3();
						point.x = worldPoint[0];
						point.y = worldPoint[1];
						point.z = worldPoint[2];
						response.m_aShapePointsWorld.Insert(point);
					}
				}
			}
		}

		response.status = "ok";
		response.errorCode = "";
		response.message = "Context read without changing Workbench state";
		return response;
	}
}
