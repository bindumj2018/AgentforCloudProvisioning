import os
import streamlit as st
from dotenv import load_dotenv
from agent import (
    extract_yaml_template,
    simulate_deployment,
    stream_response,
    validate_cloudformation_template,
)

load_dotenv()

st.set_page_config(
    page_title="CloudFormation AI Agent",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.title("CloudFormation AI Agent")
st.caption("Streamlit UI → Agent orchestration → Groq LLM | 5-step CloudFormation pipeline")

SAMPLE_TEMPLATE = """AWSTemplateFormatVersion: '2010-09-09'
Description: A valid CloudFormation template for a VPC, private EC2 instance, and RDS database.

Resources:
  VPC:
    Type: AWS::EC2::VPC
    Properties:
      CidrBlock: 10.0.0.0/16
      EnableDnsSupport: true
      EnableDnsHostnames: true

  PublicSubnet:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref VPC
      CidrBlock: 10.0.1.0/24
      MapPublicIpOnLaunch: true
      AvailabilityZone: us-west-2a

  PrivateSubnet:
    Type: AWS::EC2::Subnet
    Properties:
      VpcId: !Ref VPC
      CidrBlock: 10.0.2.0/24
      AvailabilityZone: us-west-2b

  InternetGateway:
    Type: AWS::EC2::InternetGateway

  VPCGatewayAttachment:
    Type: AWS::EC2::VPCGatewayAttachment
    Properties:
      VpcId: !Ref VPC
      InternetGatewayId: !Ref InternetGateway

  PublicRouteTable:
    Type: AWS::EC2::RouteTable
    Properties:
      VpcId: !Ref VPC

  PublicRoute:
    Type: AWS::EC2::Route
    DependsOn: VPCGatewayAttachment
    Properties:
      RouteTableId: !Ref PublicRouteTable
      DestinationCidrBlock: 0.0.0.0/0
      GatewayId: !Ref InternetGateway

  PublicSubnetRouteTableAssociation:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PublicSubnet
      RouteTableId: !Ref PublicRouteTable

  EIPNat:
    Type: AWS::EC2::EIP
    Properties:
      Domain: vpc

  NATGateway:
    Type: AWS::EC2::NatGateway
    Properties:
      AllocationId: !GetAtt EIPNat.AllocationId
      SubnetId: !Ref PublicSubnet

  PrivateRouteTable:
    Type: AWS::EC2::RouteTable
    Properties:
      VpcId: !Ref VPC

  PrivateSubnetRouteTableAssociation:
    Type: AWS::EC2::SubnetRouteTableAssociation
    Properties:
      SubnetId: !Ref PrivateSubnet
      RouteTableId: !Ref PrivateRouteTable

  PrivateRoute:
    Type: AWS::EC2::Route
    DependsOn: NATGateway
    Properties:
      RouteTableId: !Ref PrivateRouteTable
      DestinationCidrBlock: 0.0.0.0/0
      NatGatewayId: !Ref NATGateway

  EC2SecurityGroup:
    Type: AWS::EC2::SecurityGroup
    Properties:
      GroupDescription: EC2 security group for private instance
      VpcId: !Ref VPC
      SecurityGroupIngress:
        - IpProtocol: tcp
          FromPort: 22
          ToPort: 22
          CidrIp: 10.0.0.0/16
        - IpProtocol: tcp
          FromPort: 80
          ToPort: 80
          CidrIp: 10.0.0.0/16

  EC2Instance:
    Type: AWS::EC2::Instance
    Properties:
      ImageId: ami-0c94855ba95c71c99
      InstanceType: t2.micro
      VpcSecurityGroupIds:
        - !Ref EC2SecurityGroup
      SubnetId: !Ref PrivateSubnet

  RDSSecurityGroup:
    Type: AWS::EC2::SecurityGroup
    Properties:
      GroupDescription: RDS security group
      VpcId: !Ref VPC
      SecurityGroupIngress:
        - IpProtocol: tcp
          FromPort: 3306
          ToPort: 3306
          SourceSecurityGroupId: !Ref EC2SecurityGroup

  RDSDBSubnetGroup:
    Type: AWS::RDS::DBSubnetGroup
    Properties:
      DBSubnetGroupDescription: RDS DB subnet group
      SubnetIds:
        - !Ref PrivateSubnet

  RDSDBInstance:
    Type: AWS::RDS::DBInstance
    Properties:
      DBInstanceClass: db.t2.micro
      DBInstanceIdentifier: my-rds-instance
      Engine: mysql
      AllocatedStorage: 20
      MasterUsername: admin
      MasterUserPassword: Admin1234!
      VpcSecurityGroupIds:
        - !Ref RDSSecurityGroup
      DBSubnetGroupName: !Ref RDSDBSubnetGroup
      PubliclyAccessible: false
"""

api_key = os.getenv("GROQ_API_KEY")

with st.sidebar:
    st.header("Quick Start")
    st.markdown(
        "1. Add your Groq API key to a `.env` file.\n"
        "2. Run `streamlit run app.py`.\n"
        "3. Enter a cloud request and hit Run."
    )
    st.write("---")
    st.subheader("5-step pipeline")
    st.markdown(
        "1. Analyze the request\n"
        "2. Generate CloudFormation YAML\n"
        "3. Validate the template\n"
        "4. Simulate deployment\n"
        "5. Provide summary and next steps"
    )
    st.write("---")
    st.subheader("Example prompts")
    examples = [
        "Create a VPC with public and private subnets, an EC2 instance, and an RDS database.",
        "Build an S3 bucket with versioning and a Lambda function triggered on object upload.",
        "Generate an ECS service with Fargate, ALB, and autoscaling for 4 containers.",
    ]
    for example in examples:
        if st.button(example, key=example):
            st.session_state.user_input = example

if "user_input" not in st.session_state:
    st.session_state.user_input = ""

user_input = st.text_area(
    "Describe the AWS infrastructure you want in plain English:",
    value=st.session_state.user_input,
    height=220,
)

if st.button("Run"):
    if not api_key:
        st.error("Missing GROQ_API_KEY in .env. Copy .env.example to .env and add your key.")
    elif not user_input.strip():
        st.warning("Please enter a request before clicking Run.")
    else:
        response_area = st.empty()
        validation_area = st.empty()
        simulation_area = st.empty()

        try:
            response_text = ""
            response_area.info("Running the 5-step agent pipeline...")
            for chunk in stream_response(user_input, api_key):
                response_text += chunk
                response_area.code(response_text, language="yaml")

            yaml_text = extract_yaml_template(response_text)
            errors, template = validate_cloudformation_template(yaml_text)

            if errors:
                validation_area.error("Template validation found issues:")
                for err in errors:
                    validation_area.write(f"- {err}")
            else:
                validation_area.success("Template validation passed.")

            if template is not None:
                simulation_result = simulate_deployment(template)
                simulation_area.markdown("### Deployment simulation")
                simulation_area.code(simulation_result)

            st.success("Agent pipeline complete.")
        except Exception as exc:
            st.error(f"Error: {exc}")
            response_area.text("---")

st.markdown("---")
with st.expander("Correct sample CloudFormation template"):
    st.code(SAMPLE_TEMPLATE, language="yaml")

st.write(
    "This project uses a local Streamlit UI, an agent orchestration layer, and the Groq LLM API to produce CloudFormation templates and simulate deployment."
)
