import json
import re
from typing import Generator, Any, Dict, List, Optional, Tuple

import requests
import yaml

GROQ_STREAM_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_LEGACY_STREAM_URL = "https://api.groq.com/openai/v1/responses"


def build_system_prompt() -> str:
    return (
        "You are an expert DevOps engineer and CloudFormation specialist. "
        "When given a plain-English request, you must follow a 5-step reasoning pipeline: "
        "1. Analyze the request, 2. Generate valid AWS CloudFormation YAML, "
        "3. Validate the template, 4. Simulate a deployment summary, and 5. Provide a clear summary and next steps. "
        "Return the answer with clearly labeled sections: ANALYSIS, TEMPLATE, VALIDATION, SIMULATION, SUMMARY. "
        "For TEMPLATE output, provide CloudFormation YAML inside triple backticks. "
        "The template must include a VPC, public and private subnets, an InternetGateway and public route, "
        "security groups, an EC2 instance in the private subnet, and an RDS DBSubnetGroup with a DBInstance in private subnet(s) only. "
        "Do not put RDS subnet group SubnetIds in a public subnet. "
        "Ensure RDS includes Engine, AllocatedStorage, MasterUsername, MasterUserPassword, VpcSecurityGroupIds as a list, and DBSubnetGroupName. "
        "Only return sections relevant to the requested infrastructure. "
        "Do not include any unrelated resources such as S3 buckets, Lambda functions, ECS clusters, or ALBs unless the user explicitly asks for them. "
        "If the request is about VPC/EC2/RDS, do not generate any S3, Lambda, ECS, or ALB resources. "
        "If the user provides an example template and says it is the correct desired output, produce only the corrected template and explanation. "
        "Do not include unrelated chat text outside the sections."
    )


def build_request_payload(user_input: str, model: str = "llama-3.1-8b-instant", temperature: float = 0.0) -> dict:
    return {
        "model": model,
        "temperature": temperature,
        "max_tokens": 1800,
        "stream": True,
        "messages": [
            {"role": "system", "content": build_system_prompt()},
            {"role": "user", "content": user_input},
        ],
    }


def get_headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
    }


def parse_sse_event(text: str) -> str:
    if text.startswith("data: "):
        text = text[len("data: "):]
    if text in ("[DONE]", ""):
        return ""
    payload = json.loads(text)
    if isinstance(payload, dict):
        if "output" in payload:
            output = payload["output"]
            if isinstance(output, dict) and "content" in output:
                content = output["content"]
                if isinstance(content, list):
                    return "".join(str(item) for item in content)
                return str(content)
        if "choices" in payload:
            choices = payload["choices"]
            if choices and isinstance(choices, list):
                delta = choices[0].get("delta") or choices[0].get("message")
                if isinstance(delta, dict):
                    return delta.get("content", "")
    return ""


def extract_yaml_template(text: str) -> str:
    code_blocks = re.findall(r"```(?:yaml|yml)?\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if code_blocks:
        return code_blocks[0].strip()
    # If no fenced block, attempt to find the YAML start
    match = re.search(r"(AWSTemplateFormatVersion:.*)$", text, re.DOTALL)
    return match.group(1).strip() if match else ""


def validate_cloudformation_template(yaml_text: str) -> Tuple[List[str], Optional[Dict[str, Any]]]:
    errors: List[str] = []
    if not yaml_text:
        errors.append("No CloudFormation YAML template was detected in the response.")
        return errors, None

    try:
        class CloudFormationSafeLoader(yaml.SafeLoader):
            pass

        def construct_unknown(loader, tag_suffix, node):
            if isinstance(node, yaml.ScalarNode):
                return loader.construct_scalar(node)
            if isinstance(node, yaml.SequenceNode):
                return loader.construct_sequence(node)
            if isinstance(node, yaml.MappingNode):
                return loader.construct_mapping(node)
            return None

        CloudFormationSafeLoader.add_multi_constructor("!", construct_unknown)
        template = yaml.load(yaml_text, Loader=CloudFormationSafeLoader)
    except yaml.YAMLError as exc:
        errors.append(f"YAML parsing error: {exc}")
        return errors, None

    if not isinstance(template, dict):
        errors.append("CloudFormation template should be a YAML mapping.")
        return errors, None

    resources = template.get("Resources")
    if not isinstance(resources, dict):
        errors.append("Missing or invalid Resources section.")
        return errors, None

    db_subnet_defined = any(
        res.get("Type") == "AWS::RDS::DBSubnetGroup" for res in resources.values() if isinstance(res, dict)
    )

    for logical_id, resource in resources.items():
        if not isinstance(resource, dict):
            errors.append(f"Resource {logical_id} must be an object.")
            continue

        resource_type = resource.get("Type")
        props = resource.get("Properties", {})

        if resource_type == "AWS::EC2::Instance":
            sg_ids = props.get("VpcSecurityGroupIds")
            if sg_ids is None:
                errors.append("EC2Instance is missing VpcSecurityGroupIds.")
            elif not isinstance(sg_ids, list):
                errors.append("EC2Instance.VpcSecurityGroupIds must be a list.")

        if resource_type == "AWS::RDS::DBInstance":
            if "Engine" not in props:
                errors.append("RDSInstance requires Engine.")
            if "AllocatedStorage" not in props:
                errors.append("RDSInstance requires AllocatedStorage.")
            if "DBSubnetGroupName" not in props:
                errors.append("RDSInstance requires DBSubnetGroupName.")
            if "MasterUsername" not in props or "MasterUserPassword" not in props:
                errors.append("RDSInstance requires MasterUsername and MasterUserPassword.")
            sg_ids = props.get("VpcSecurityGroupIds")
            if sg_ids is None:
                errors.append("RDSInstance is missing VpcSecurityGroupIds.")
            elif not isinstance(sg_ids, list):
                errors.append("RDSInstance.VpcSecurityGroupIds must be a list.")

            if "DBSubnetGroupName" in props and not db_subnet_defined:
                errors.append("RDSInstance references DBSubnetGroupName, but no AWS::RDS::DBSubnetGroup resource was defined.")

            if db_subnet_defined:
                subnet_group = next(
                    (res for res in resources.values() if isinstance(res, dict) and res.get("Type") == "AWS::RDS::DBSubnetGroup"),
                    None,
                )
                if subnet_group:
                    subnets = subnet_group.get("Properties", {}).get("SubnetIds")
                    if not subnets or not isinstance(subnets, list):
                        errors.append("AWS::RDS::DBSubnetGroup must include a list of SubnetIds.")
                    else:
                        for subnet_ref in subnets:
                            if isinstance(subnet_ref, str) and "Public" in subnet_ref:
                                errors.append("AWS::RDS::DBSubnetGroup should not include public subnet IDs.")

        if resource_type == "AWS::EC2::Instance":
            if isinstance(props.get("SubnetId"), str) and "Public" in props.get("SubnetId"):
                errors.append("EC2 instance is placed in a public subnet; the design calls for a private subnet.")

    return errors, template


def simulate_deployment(template: Dict[str, Any]) -> str:
    resources = template.get("Resources", {})
    summary_lines = ["Simulated deployment plan:"]
    if not resources:
        return "No resources were found to simulate."

    for logical_id, resource in resources.items():
        if not isinstance(resource, dict):
            continue
        res_type = resource.get("Type", "Unknown")
        summary_lines.append(f"- {logical_id} ({res_type}) would be created.")

    return "\n".join(summary_lines)


def stream_response(user_input: str, api_key: str) -> Generator[str, None, None]:
    payload = build_request_payload(user_input)
    headers = get_headers(api_key)
    last_error = None

    for endpoint in (GROQ_STREAM_URL, GROQ_LEGACY_STREAM_URL):
        try:
            response = requests.post(endpoint, headers=headers, json=payload, stream=True, timeout=120)
            if response.status_code == 404:
                last_error = f"Endpoint not found: {endpoint}"
                continue
            if not response.ok:
                body = response.text.strip()
                raise requests.HTTPError(f"HTTP {response.status_code}: {body}", response=response)

            content_type = response.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                for raw_line in response.iter_lines(decode_unicode=True):
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
                    piece = parse_sse_event(line)
                    if piece:
                        yield piece
                return

            try:
                payload = response.json()
                if "error" in payload:
                    raise RuntimeError(json.dumps(payload["error"]))
                if "choices" in payload and payload["choices"]:
                    message = payload["choices"][0].get("message", {})
                    if isinstance(message, dict):
                        yield message.get("content", "")
                        return
                if "output" in payload:
                    output = payload["output"]
                    if isinstance(output, dict) and "content" in output:
                        content = output["content"]
                        if isinstance(content, list):
                            yield "".join(str(item) for item in content)
                            return
                yield json.dumps(payload)
                return
            except ValueError:
                yield response.text
                return

        except requests.RequestException as exc:
            last_error = str(exc)
            continue

    raise RuntimeError(
        "Groq API request failed. "
        "Tried endpoints https://api.groq.com/openai/v1/chat/completions and https://api.groq.com/openai/v1/responses. "
        f"Last error: {last_error}"
    )
