/**
 * SPDX-License-Identifier: MIT
 * Standalone read-only survey bridge candidate. UNVERIFIED_LIVE.
 * APIFunc: EnfusionMCP_ReadScene
 */

class EnfusionMCP_SceneRequest : JsonApiStruct
{
	string protocolVersion;
	string expectedWorld;

	void EnfusionMCP_SceneRequest()
	{
		RegV("protocolVersion");
		RegV("expectedWorld");
	}
}

class EnfusionMCP_SceneError : JsonApiStruct
{
	protected string m_ErrorCode;

	void EnfusionMCP_SceneError(string code)
	{
		m_ErrorCode = code;
	}

	override void OnPack()
	{
		StoreString("status", "error");
		StoreString("errorCode", m_ErrorCode);
	}
}

class EnfusionMCP_SceneVec3 : JsonApiStruct
{
	protected vector m_Value;

	void EnfusionMCP_SceneVec3(vector value)
	{
		m_Value = value;
	}

	override void OnPack()
	{
		StoreFloat("x", m_Value[0]);
		StoreFloat("y", m_Value[1]);
		StoreFloat("z", m_Value[2]);
	}
}

class EnfusionMCP_SceneEntity : JsonApiStruct
{
	string className;
	string parentClass;
	int parentIndex;
	int childCount;
	string shapeKind;
	bool closed;
	int pointCount;
	ref array<ref EnfusionMCP_SceneVec3> points;
	ref array<ref EnfusionMCP_SceneVec3> inTangents;
	ref array<ref EnfusionMCP_SceneVec3> outTangents;

	void EnfusionMCP_SceneEntity()
	{
		parentIndex = -1;
		shapeKind = "none";
		points = {};
		inTangents = {};
		outTangents = {};
	}

	override void OnPack()
	{
		StoreString("className", className);
		StoreString("parentClass", parentClass);
		StoreInteger("parentIndex", parentIndex);
		StoreInteger("childCount", childCount);
		StoreString("shapeKind", shapeKind);
		StoreBoolean("closed", closed);
		StoreInteger("pointCount", pointCount);

		StartArray("points");
		foreach (EnfusionMCP_SceneVec3 point : points)
			ItemObject(point);
		EndArray();
		StartArray("inTangents");
		foreach (EnfusionMCP_SceneVec3 inTangent : inTangents)
			ItemObject(inTangent);
		EndArray();
		StartArray("outTangents");
		foreach (EnfusionMCP_SceneVec3 outTangent : outTangents)
			ItemObject(outTangent);
		EndArray();
	}
}

class EnfusionMCP_SceneResponse : JsonApiStruct
{
	string protocolVersion;
	string worldPath;
	string worldAbsolutePath;
	int subscene;
	ref EnfusionMCP_SceneVec3 cameraPosition;
	ref EnfusionMCP_SceneVec3 cameraDirection;
	ref array<ref EnfusionMCP_SceneEntity> selection;

	void EnfusionMCP_SceneResponse()
	{
		selection = {};
	}

	override void OnPack()
	{
		StoreString("status", "ok");
		StoreString("protocolVersion", protocolVersion);
		StoreString("worldPath", worldPath);
		StoreString("worldAbsolutePath", worldAbsolutePath);
		StoreInteger("subscene", subscene);
		StoreObject("cameraPosition", cameraPosition);
		StoreObject("cameraDirection", cameraDirection);
		StoreInteger("selectionCount", selection.Count());

		StartArray("selection");
		foreach (EnfusionMCP_SceneEntity entry : selection)
			ItemObject(entry);
		EndArray();
	}
}

class EnfusionMCP_ReadScene : NetApiHandler
{
	static const string PROTOCOL_VERSION = "enfusion-mcp-scene-v1";
	static const int MAX_WORLD_PATH_LENGTH = 512;
	static const int MAX_WORLD_ABSOLUTE_PATH_LENGTH = 4096;
	static const int MAX_CLASS_LENGTH = 128;
	static const int MAX_SELECTION = 64;
	static const int MAX_POINTS = 1024;
	static const float MAX_COORDINATE = 1000000.0;

	override JsonApiStruct GetRequest()
	{
		return new EnfusionMCP_SceneRequest();
	}

	override JsonApiStruct GetResponse(JsonApiStruct request)
	{
		EnfusionMCP_SceneRequest typedRequest = EnfusionMCP_SceneRequest.Cast(request);
		if (!typedRequest || typedRequest.expectedWorld.Length() > MAX_WORLD_PATH_LENGTH
			|| (!typedRequest.expectedWorld.StartsWith("$") && !typedRequest.expectedWorld.StartsWith("{")))
			return new EnfusionMCP_SceneError("INVALID_REQUEST");
		if (typedRequest.protocolVersion != PROTOCOL_VERSION)
			return new EnfusionMCP_SceneError("PROTOCOL_MISMATCH");

		WorldEditor worldEditor = Workbench.GetModule(WorldEditor);
		if (!worldEditor)
			return new EnfusionMCP_SceneError("WORLD_EDITOR_NOT_RUNNING");
		WorldEditorAPI api = worldEditor.GetApi();
		if (!api)
			return new EnfusionMCP_SceneError("WORLD_EDITOR_API_UNAVAILABLE");
		if (api.IsGameMode())
			return new EnfusionMCP_SceneError("EDIT_MODE_REQUIRED");
		if (api.IsPrefabEditMode())
			return new EnfusionMCP_SceneError("PREFAB_MODE_FORBIDDEN");
		if (api.IsDoingEditAction() || api.UndoOrRedoIsRestoring())
			return new EnfusionMCP_SceneError("EDITOR_BUSY");
		if (!api.GetWorld())
			return new EnfusionMCP_SceneError("WORLD_UNAVAILABLE");

		string worldPath;
		api.GetWorldPath(worldPath);
		int subscene = api.GetCurrentSubScene();
		if (worldPath != typedRequest.expectedWorld || subscene < 0)
			return new EnfusionMCP_SceneError("STALE_WORLD");
		string worldAbsolutePath;
		if (!ReadAbsoluteWorldPath(worldPath, worldAbsolutePath))
			return new EnfusionMCP_SceneError("PROJECT_UNVERIFIED");

		int selectionCount = api.GetSelectedEntitiesCount();
		if (selectionCount < 0 || selectionCount > MAX_SELECTION)
			return new EnfusionMCP_SceneError("SELECTION_LIMIT");

		vector cameraDirection = vector.Zero;
		vector cameraPosition = SCR_WorldEditorToolHelper.GetWorldEditorCameraPosition(cameraDirection);
		if (!IsFiniteVector(cameraPosition) || !IsFiniteVector(cameraDirection)
			|| (cameraDirection[0] == 0 && cameraDirection[1] == 0 && cameraDirection[2] == 0))
			return new EnfusionMCP_SceneError("CAMERA_UNAVAILABLE");

		array<IEntitySource> sources = {};
		for (int index = 0; index < selectionCount; index++)
		{
			IEntitySource source = api.GetSelectedEntity(index);
			if (!source || sources.Find(source) != -1)
				return new EnfusionMCP_SceneError("SELECTION_UNAVAILABLE");
			sources.Insert(source);
		}

		EnfusionMCP_SceneResponse response = new EnfusionMCP_SceneResponse();
		response.protocolVersion = PROTOCOL_VERSION;
		response.worldPath = worldPath;
		response.worldAbsolutePath = worldAbsolutePath;
		response.subscene = subscene;
		response.cameraPosition = new EnfusionMCP_SceneVec3(cameraPosition);
		response.cameraDirection = new EnfusionMCP_SceneVec3(cameraDirection);

		int remainingPoints = MAX_POINTS;
		foreach (IEntitySource source : sources)
		{
			IEntity entity = api.SourceToEntity(source);
			if (!entity)
				return new EnfusionMCP_SceneError("SELECTION_UNAVAILABLE");
			EnfusionMCP_SceneEntity entry = new EnfusionMCP_SceneEntity();
			entry.className = source.GetClassName();
			entry.childCount = source.GetNumChildren();
			if (entry.className == "" || entry.className.Length() > MAX_CLASS_LENGTH || entry.childCount < 0)
				return new EnfusionMCP_SceneError("SELECTION_UNAVAILABLE");

			BaseContainer parent = source.GetParent();
			if (parent)
			{
				entry.parentClass = parent.GetClassName();
				if (entry.parentClass == "" || entry.parentClass.Length() > MAX_CLASS_LENGTH)
					return new EnfusionMCP_SceneError("SELECTION_UNAVAILABLE");
				for (int parentIndex = 0; parentIndex < selectionCount; parentIndex++)
				{
					BaseContainer selectedContainer = sources[parentIndex];
					if (selectedContainer == parent)
					{
						entry.parentIndex = parentIndex;
						break;
					}
				}
			}

			string code = ReadShape(entity, entry, remainingPoints);
			if (code != "")
				return new EnfusionMCP_SceneError(code);
			remainingPoints -= entry.pointCount;
			response.selection.Insert(entry);
		}

		if (!SelectionIsConsistent(response.selection))
			return new EnfusionMCP_SceneError("SELECTION_UNAVAILABLE");
		return response;
	}

	protected static bool ReadAbsoluteWorldPath(string worldPath, out string absolutePath)
	{
		// Resolve the observed, matched resource. Python validates the project boundary.
		if (!Workbench.GetAbsolutePath(worldPath, absolutePath, true))
			return false;
		absolutePath.Replace("/", "\\");
		if (absolutePath.Length() < 4 || absolutePath.Length() > MAX_WORLD_ABSOLUTE_PATH_LENGTH
			|| absolutePath.Substring(1, 2) != ":\\")
			return false;
		string drive = absolutePath.Substring(0, 1);
		drive.ToUpper();
		int driveCode = drive.ToAscii(0);
		return driveCode >= 65 && driveCode <= 90;
	}

	protected static bool SelectionIsConsistent(notnull array<ref EnfusionMCP_SceneEntity> selection)
	{
		int count = selection.Count();
		array<int> selectedChildren = {};
		selectedChildren.Resize(count);
		for (int index = 0; index < count; index++)
		{
			int parentIndex = selection[index].parentIndex;
			if (parentIndex < 0)
				continue;
			if (selection[parentIndex].className != selection[index].parentClass)
				return false;
			selectedChildren[parentIndex]++;
			if (selectedChildren[parentIndex] > selection[parentIndex].childCount)
				return false;
			for (int depth = 1; parentIndex >= 0; depth++)
			{
				if (depth >= count)
					return false;
				parentIndex = selection[parentIndex].parentIndex;
			}
		}
		return true;
	}

	protected static string ReadShape(IEntity entity, EnfusionMCP_SceneEntity entry, int remainingPoints)
	{
		ShapeEntity shape = ShapeEntity.Cast(entity);
		SplineShapeEntity spline = SplineShapeEntity.Cast(entity);
		PolylineShapeEntity polyline = PolylineShapeEntity.Cast(entity);
		if ((entry.className == "SplineShapeEntity" && !spline)
			|| (entry.className == "PolylineShapeEntity" && !polyline))
			return "SHAPE_UNAVAILABLE";
		if (!shape)
			return "";
		if (spline)
			entry.shapeKind = "spline";
		else if (polyline)
			entry.shapeKind = "polyline";
		else
			return "SHAPE_UNAVAILABLE";

		int pointCount = shape.GetPointCount();
		if (pointCount < 0 || pointCount > remainingPoints)
			return "SHAPE_LIMIT";
		array<vector> positions = {};
		shape.GetPointsPositions(positions);
		if (positions.Count() != pointCount)
			return "SHAPE_UNAVAILABLE";
		entry.closed = shape.IsClosed();
		entry.pointCount = pointCount;
		// Preserve native position and tangent values without coordinate conversion.
		vector missingTangent = Vector(MAX_COORDINATE + 1, MAX_COORDINATE + 1, MAX_COORDINATE + 1);
		for (int index = 0; index < pointCount; index++)
		{
			vector position = positions[index];
			if (!IsFiniteVector(position))
				return "INVALID_SHAPE_COORDINATE";
			entry.points.Insert(new EnfusionMCP_SceneVec3(position));
			if (spline)
			{
				vector inTangent = missingTangent;
				vector outTangent = missingTangent;
				spline.GetTangents(index, inTangent, outTangent);
				if (!IsFiniteVector(inTangent) || !IsFiniteVector(outTangent))
					return "INVALID_SHAPE_COORDINATE";
				entry.inTangents.Insert(new EnfusionMCP_SceneVec3(inTangent));
				entry.outTangents.Insert(new EnfusionMCP_SceneVec3(outTangent));
			}
		}
		return "";
	}

	protected static bool IsFiniteVector(vector value)
	{
		return IsFiniteCoordinate(value[0]) && IsFiniteCoordinate(value[1]) && IsFiniteCoordinate(value[2]);
	}

	protected static bool IsFiniteCoordinate(float value)
	{
		return value == value && Math.AbsFloat(value) <= MAX_COORDINATE;
	}
}
